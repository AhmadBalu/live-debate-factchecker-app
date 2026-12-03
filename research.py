"""Agentic web research through the local Trawl (Camoufox/FlareSolverr) engine.

The loop, per claim:
    1. plan      - LLM writes 3 search queries, one aimed at authoritative domains
    2. search    - DuckDuckGo HTML through Trawl, parsed to title/url/snippet
    3. rank      - authority prior over domains, plus snippet/claim overlap
    4. read      - fetch the top pages through Trawl, strip to readable text
    5. select    - pick the passages that actually bear on the claim
    6. cite      - return passages with URL + title so the verdict is traceable

Everything is wrapped so a dead scraper degrades to a smaller evidence set
rather than raising.
"""
from __future__ import annotations

import html as htmllib
import base64
import json
import math
import re
import time
import urllib.parse
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

TRAWL = "http://localhost:8191/v1"
_TRAWL_SEM = threading.Semaphore(3)   # three page loads at once is what the browser sustains
_HTML_CACHE: dict[str, tuple[float, str]] = {}
_SEARCH_CACHE: dict[str, tuple[float, list]] = {}
CACHE_TTL = 600
UA_TIMEOUT = 75_000
PAGE_TIMEOUT_MS = 2_800
SEARCH_TIMEOUT_MS = 4_000
SEARCH_BUDGET_S = 3.0       # all queries together, not each   # a stalled search must not hold the whole check
PAGE_TTL = 900            # seconds a fetched page stays reusable
_PAGE_CACHE: dict = {}    # url -> (fetched_at, html)     # a page that has not answered in 7 s is not worth the room's time

AUTHORITY = {
    "wikipedia.org": 10, "britannica.com": 9,
    "reuters.com": 10, "apnews.com": 10, "bbc.co.uk": 9, "bbc.com": 9,
    "nytimes.com": 8, "washingtonpost.com": 8, "theguardian.com": 8,
    "aljazeera.com": 7, "arabnews.com": 6,
    "who.int": 9, "un.org": 9, "worldbank.org": 9, "imf.org": 9,
    "europa.eu": 8, "gov.uk": 8,
    "nature.com": 9, "science.org": 9, "thelancet.com": 9,
    "sipri.org": 8, "pewresearch.org": 8, "ourworldindata.org": 8,
    "history.com": 7, "nationalgeographic.com": 7, "smithsonianmag.com": 7,
    "biography.com": 6, "loc.gov": 9, "nasa.gov": 9, "noaa.gov": 9,
    "npr.org": 7, "pbs.org": 7, "economist.com": 8, "ft.com": 8,
    "saudigazette.com.sa": 7, "alarabiya.net": 6, "gulfnews.com": 6,
    "thenationalnews.com": 6, "timesofisrael.com": 6, "jpost.com": 6,
    "gallup.com": 7, "statista.com": 6, "cia.gov": 9,
    "factcheck.org": 8, "politifact.com": 8, "snopes.com": 7, "fullfact.org": 8,
    "nbcnews.com": 7, "cbsnews.com": 7, "abcnews.go.com": 7, "cnn.com": 6,
    "usatoday.com": 6, "bloomberg.com": 8, "cnbc.com": 6, "time.com": 6,
    "newsweek.com": 5, "politico.com": 6, "axios.com": 6, "latimes.com": 6,
    "wsj.com": 8, "telegraph.co.uk": 7, "independent.co.uk": 6, "sky.com": 6,
    "dw.com": 7, "france24.com": 6, "cbc.ca": 7, "scmp.com": 5, "ft.com": 8,
}
JUNK = ("facebook.com", "x.com", "twitter.com", "instagram.com", "tiktok.com",
        "pinterest.", "quora.com", "reddit.com", "youtube.com", "medium.com",
        "wikihow.com", "blogspot.", "wordpress.com", "tumblr.com", "answers.com",
        "thetoptens.com", "toptenz.net", "buzzfeed.com", "upworthy.com",
        # self-published: anyone can post, so a Substack essay must never be the
        # citation on a "Supported" card (it was, for a 165-million casualty claim)
        "substack.com", "ghost.io", "hashnode.com", "dev.to", "notion.site",
        "wixsite.com", "weebly.com", "blogger.com", "livejournal.com")

# Content farms: recipe, quiz and "facts" sites rank by keyword, not by accuracy, and
# they were producing confident SUPPORTED verdicts for invented claims.
JUNK_PAT = ("recipe", "cuisine", "quiz", "trivia", "buzz", "viral", "top10",
            "top-ten", "factnest", "cuetheapp", "enigmatic", "answers", "howto",
            "how-to", "listicle", "celebrity", "gossip",
            # seen producing confident verdicts on invented claims
            "quranzen", "truecrime", "homework.study", "voxos.ai", "howheight",
            "discoverwildscience", "seconda-volta", "peterschulte", "historyfacts",
            "mobee.", "study.com", "ask.com", "reference.com")


def _post(payload: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(
        TRAWL, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def trawl_get(url: str, max_timeout: int = UA_TIMEOUT) -> str:
    """Fetch a URL through Trawl. Returns HTML or '' on any failure."""
    hit = _HTML_CACHE.get(url)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    with _TRAWL_SEM:
        try:
            # Trawl's maxTimeout only covers page load; a request queued behind a
            # restarting browser can hang far longer than that. Cap our own socket
            # wait so one slow fetch cannot eat the whole check's budget.
            d = _post({"cmd": "request.get", "url": url, "maxTimeout": max_timeout},
                      timeout=max(5, int(max_timeout / 1000) + 2))
        except Exception:
            return ""
    if d.get("status") != "ok":
        return ""
    sol = d.get("solution") or {}
    if str(sol.get("status", 0)) != "200":
        return ""
    page = sol.get("response") or ""
    if page:
        _HTML_CACHE[url] = (time.time(), page)
    return page


# ------------------------------------------------------------------ search
def ddg_search(query: str, limit: int = 8) -> list[dict]:
    key = f"{query}|{limit}"
    hit = _SEARCH_CACHE.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query)
    page = trawl_get(url, max_timeout=SEARCH_TIMEOUT_MS)
    if not page:
        return []
    if re.search(r"captcha|anomaly", page, re.I):
        return []
    out = []
    for href, title in re.findall(
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S
    ):
        if "uddg=" in href:
            href = urllib.parse.unquote(href.split("uddg=")[1].split("&")[0])
        if not href.startswith("http"):
            continue
        title = re.sub(r"<[^>]+>", "", htmllib.unescape(title)).strip()
        out.append({"url": href, "title": title[:140]})
        if len(out) >= limit:
            break
    if out:
        _SEARCH_CACHE[key] = (time.time(), out)
        return out
    return bing_search(query, limit)


# Bing wraps every result in a redirect (bing.com/ck/a?...&u=a1<base64>), and the old
# parser skipped anything containing "bing.com" -- so the fallback returned zero
# results for every query and silently did nothing when DuckDuckGo rate-limited.
def _bing_target(href: str) -> str:
    m = re.search(r"[?&](?:amp;)?u=a1([A-Za-z0-9_\-=]+)", href)
    if not m:
        return href if href.startswith("http") and "bing.com" not in href else ""
    b = m.group(1).replace("-", "+").replace("_", "/")
    b += "=" * (-len(b) % 4)
    try:
        out = base64.urlsafe_b64decode(b).decode("utf-8", "replace")
    except Exception:
        return ""
    return out if out.startswith("http") else ""


# DuckDuckGo rate-limits without warning: the page comes back 200 with no results.
# Bing is the fallback because it answers in ~0.2 s and needs no key.
def bing_search(query: str, limit: int = 8) -> list[dict]:
    key = f"bing:{query}|{limit}"
    hit = _SEARCH_CACHE.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    url = "https://www.bing.com/search?q=" + urllib.parse.quote_plus(query)
    page = trawl_get(url, max_timeout=SEARCH_TIMEOUT_MS)
    if not page:
        return []
    out = []
    for m in re.finditer(r"<h2[^>]*>.*?<a[^>]*href=\"(https?://[^\"]+)\"[^>]*>(.*?)</a>",
                         page, re.S):
        href = _bing_target(htmllib.unescape(m.group(1)))
        if not href:
            continue
        title = m.group(2)
        if any(x in href for x in ("bing.com", "microsoft.com/", "go.microsoft", "msn.com")):
            continue
        title = re.sub(r"<[^>]+>", "", htmllib.unescape(title)).strip()
        out.append({"url": href, "title": title[:140]})
        if len(out) >= limit:
            break
    if out:
        _SEARCH_CACHE[key] = (time.time(), out)
    return out


# ------------------------------------------------------------------ read
def html_to_text(page: str) -> str:
    page = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header)\b.*?</\1>", " ", page)
    page = re.sub(r"(?is)<!--.*?-->", " ", page)
    page = re.sub(r"(?i)</(p|div|li|h[1-6]|tr|br)>", "\n", page)
    page = re.sub(r"<[^>]+>", " ", page)
    page = htmllib.unescape(page)
    page = re.sub(r"[ \t\u00a0]+", " ", page)
    page = re.sub(r"\n\s*\n+", "\n", page)
    return page.strip()


STOP = set("""a an the of to in on for and or but is are was were be been being this that
these those it its as at by with from into than then there their they them we our you your
he she his her has have had not no nor so if about over under more most less least such
which who whom whose what when where why how all any both each few some can could may might
must shall should will would do does did done also very just only own same too s t""".split())


def _tokens(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP and len(w) > 2]


def select_passages(text: str, claim: str, limit: int = 3) -> list[str]:
    """Sentences that actually bear on the claim, ranked by entity/number overlap."""
    ct = _tokens(claim)
    cset = set(ct)
    cnums = set(re.findall(r"\d[\d,.]*", claim))
    sents = re.split(r"(?<=[.!?])\s+", text)
    scored = []
    for s in sents:
        s = s.strip()
        if not (40 <= len(s) <= 700):
            continue
        st = set(_tokens(s))
        if not st:
            continue
        overlap = len(cset & st)
        if overlap < max(2, len(cset) // 6):
            continue
        score = overlap / (len(cset) ** 0.5)
        nums = set(re.findall(r"\d[\d,.]*", s))
        if cnums & nums:
            score += 2.0
        scored.append((score, s))
    scored.sort(key=lambda x: -x[0])
    return [s for _, s in scored[:limit]]


def _domain(url: str) -> str:
    try:
        return urllib.parse.urlparse(url).netloc.lower().replace("www.", "")
    except Exception:
        return ""


def is_junk(url: str) -> bool:
    d = _domain(url)
    return any(j in d for j in JUNK) or any(p in d for p in JUNK_PAT)


def _site(url: str) -> str:
    """Registrable site: en.wikipedia.org and simple.wikipedia.org are one source."""
    parts = _domain(url).split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else _domain(url)


# An opinion column is not evidence. Al Jazeera's news desk and its /opinions/ pages
# scored the same, so a comment piece claiming "165 million killed" was accepted as
# support for a contested casualty figure.
_OPINION_PATH = re.compile(r"/(opinions?|comment|comments|editorial|editorials|"
                           r"blogs?|voices?|op-?ed)/", re.I)


def _authority(url: str) -> int:
    d = _domain(url)
    if is_junk(url):
        return -50
    best = 0
    for dom, w in AUTHORITY.items():
        # dot boundary: "discovertodayinhistory.com" is not "history.com"
        if d == dom or d.endswith("." + dom):
            best = max(best, w)
    if _OPINION_PATH.search(url or ""):
        best = min(best, 2)
    if d.endswith(".gov") or ".gov." in d:
        best = max(best, 9)
    if d.endswith(".edu") or ".ac." in d:
        best = max(best, 8)
    # encyclopedic references are a legitimate second source for a simple fact
    if d.endswith("wikipedia.org"):
        best = max(best, 8)
    return best


def rank_candidates(cands: list[dict], claim: str) -> list[dict]:
    """Rank by rare-term overlap with the claim, authority only as a tiebreak.

    Plain token overlap is not enough: "hours", "week" and "spend" appear everywhere,
    so a page about anything timed will outrank the right page. Terms that appear in
    most candidates are therefore down-weighted (a small IDF over the candidate set).
    """
    ct = set(_tokens(claim))
    if not ct:
        return []

    # document frequency over the candidate pool
    df: dict[str, int] = {}
    for c in cands:
        toks = set(_tokens(c.get("title", ""))) | set(_tokens(c.get("snippet", "")))
        for t in toks:
            df[t] = df.get(t, 0) + 1
    n = max(len(cands), 1)

    def idf(t: str) -> float:
        return math.log((n + 1) / (df.get(t, 0) + 1)) + 0.2

    seen = set()
    scored = []
    for c in cands:
        key = _domain(c["url"]) + c["url"].rstrip("/").split("/")[-1]
        if key in seen or is_junk(c["url"]):
            continue
        seen.add(key)
        title_toks = set(_tokens(c.get("title", "")))
        snip_toks = set(_tokens(c.get("snippet", "")))
        shared_t = ct & title_toks
        shared_s = ct & snip_toks
        if not (shared_t or shared_s):
            continue
        # A title is the page's own summary of itself: "Worse than Dresden" is a far
        # stronger signal than the same words buried in a snippet, and a rare claim
        # term in the title is the strongest cue of all. Ranking on flat overlap let
        # a generic UN report outrank every "Gaza vs Dresden" article.
        signal = (2.0 * sum(idf(t) for t in shared_t)
                  + sum(idf(t) for t in (shared_s - shared_t))) / math.sqrt(len(ct))
        if any(idf(t) >= 1.0 for t in shared_t):
            signal += 0.9
        if signal < 0.35:
            # matched only on ubiquitous words; this is not about the claim
            continue
        scored.append((signal + 0.03 * _authority(c["url"]), c, signal))
    scored.sort(key=lambda x: -x[0])
    return [c for _, c, _s in scored]


# ------------------------------------------------------------------ loop
def research(claim: str, queries: list[str], max_pages: int = 2,
             deadline_s: float = 20.0) -> dict:
    """Contract: returns {'evidence': [...], 'trace': [...], 'queries': [...]}."""
    t0 = time.time()
    trace = []
    queries = [q for q in queries if q.strip()][:2]
    if not queries:
        return {"evidence": [], "trace": [], "queries": [], "elapsed_s": 0}

    # 1. search. The browser is the bottleneck, so the second query only runs if the
    #    first found nothing usable - two searches per claim halved throughput.
    cands = []
    for qi, q in enumerate(queries):
        remaining = SEARCH_BUDGET_S - (time.time() - t0)
        if remaining <= 0.4:
            trace.append({"step": "search_budget", "skipped": queries[qi:]})
            break
        try:
            hits = ddg_search(q) or []
        except Exception:
            hits = []
        trace.append({"step": "search", "query": q, "hits": len(hits)})
        for h in hits:
            h["query"] = q
        cands.extend(hits)
        if qi == 0 and len(rank_candidates(cands, claim)) >= 3:
            trace.append({"step": "search_enough", "from": q})
            break

    ranked = rank_candidates(cands, claim)
    trace.append({"step": "rank", "candidates": len(cands),
                  "shortlist": [c["url"] for c in ranked[:max_pages]]})
    if not ranked:
        return {"evidence": [], "trace": trace, "queries": queries,
                "elapsed_s": round(time.time() - t0, 1)}

    # 2. read. One slow site must never hold the room: pages are fetched
    # concurrently and abandoned the moment the budget runs out. Previously a
    # single page took 35 s and the whole check waited for it.
    targets = ranked[:max_pages + 1]
    fetched = []

    def grab(c):
        url = c["url"]
        hit = _PAGE_CACHE.get(url)
        if hit and time.time() - hit[0] < PAGE_TTL:
            return (c, hit[1])          # repeated domains are the common case in a debate
        try:
            page = trawl_get(url, max_timeout=PAGE_TIMEOUT_MS)
            if page and len(page) > 400:
                if len(_PAGE_CACHE) > 300:
                    _PAGE_CACHE.clear()
                _PAGE_CACHE[url] = (time.time(), page)
            return (c, page)
        except Exception:
            return (c, "")

    # enough pages ends the wait early; a straggler is not worth 10 s of stage time
    ENOUGH_PAGES = 3
    budget = max(2.5, min(deadline_s - (time.time() - t0), 3.5))
    stop_at = time.time() + budget
    ex = ThreadPoolExecutor(max_workers=len(targets) or 1)
    pending = {ex.submit(grab, c) for c in targets}
    try:
        while pending:
            remaining = stop_at - time.time()
            if remaining <= 0:
                trace.append({"step": "read_timeout", "abandoned": len(pending)})
                break
            done, pending = wait(pending, timeout=remaining, return_when=FIRST_COMPLETED)
            for f in done:
                res = f.result()
                if not res or not res[1]:
                    continue
                c, page = res
                text = html_to_text(page)
                if len(text) < 400:
                    continue
                ps = select_passages(text, claim)
                trace.append({"step": "read", "url": c["url"], "chars": len(text),
                              "passages": len(ps)})
                fetched.append((c, ps))
            if len(fetched) >= ENOUGH_PAGES:
                trace.append({"step": "read_enough", "pages": len(fetched),
                              "abandoned": len(pending)})
                break
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    evidence = []
    used_urls = set()
    for c, ps in fetched:
        if c["url"] in used_urls:
            continue
        used_urls.add(c["url"])
        for p in ps[:2]:
            evidence.append({"url": c["url"], "title": c.get("title", "")[:140],
                             "passage": p})
        if len(evidence) >= 6:
            break

    trace.append({"step": "select", "passages": len(evidence),
                  "elapsed_s": round(time.time() - t0, 1)})
    domains = len({_site(e["url"]) for e in evidence})
    # two independent domains (or three passages) is enough to judge; chasing a
    # third domain cost seconds per claim and changed few verdicts
    state = ("none" if not evidence
             else "ok" if (len(evidence) >= 2 and domains >= 2) or len(evidence) >= 3
             else "thin")
    return {"evidence": evidence[:6], "trace": trace, "queries": queries,
            "elapsed_s": round(time.time() - t0, 1), "evidence_state": state}

"""Claim extraction and web-grounded verification.

Two stages, deliberately separated:
  1. extract_claims()  - turn a spoken utterance into checkable factual claims
  2. verify_claim()    - verify ONE claim against live web sources

Stage 2 uses OpenRouter's :online plugin, which performs a real web search and
returns URL citations. That matters: Phase 2 showed that evidence quality is the
binding constraint (wrong evidence = 0.082 accuracy), so the product must not
guess from parametric memory.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request

import research

API_URL = "https://openrouter.ai/api/v1/chat/completions"
EXTRACT_MODEL = os.environ.get("EXTRACT_MODEL", "openai/gpt-4o-mini")
VERIFY_MODEL = os.environ.get("VERIFY_MODEL", "openai/gpt-4o-mini:online")

LABELS = ("SUPPORTED", "REFUTED", "UNVERIFIED", "CONFLICTING")


def _key() -> str:
    k = os.environ.get("OPENROUTER_API_KEY")
    if k:
        return k
    for line in open("/root/.hermes/.env", encoding="utf-8"):
        if line.startswith("OPENROUTER_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("OPENROUTER_API_KEY not found")


def _chat(model: str, prompt: str, *, max_tokens: int = 400, timeout: int = 75) -> dict:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": max_tokens,
    }
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {_key()}",
            "Content-Type": "application/json",
            "HTTP-Referer": "http://localhost",
            "X-Title": "Live Debate Fact Checker",
        },
    )
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"completion failed: {last}")


def _json_from(text: str) -> dict:
    """Models wrap JSON in fences and prose. Extract the first object."""
    if not text:
        return {}
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    depth = 0
    for i in range(start, len(text)) if start >= 0 else ():
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start : i + 1])
                except json.JSONDecodeError:
                    return {}
    return {}


EXTRACT_PROMPT = """You are the claim extractor in a live debate fact-checker. You read one
utterance from a speaker and return the claims that a fact-checker could verify against
published sources.

DECIDE BY THIS TEST
Ask: "could a journalist settle this by looking something up?"
  YES -> extract it.
  NO  -> say why and return nothing.

WHAT TO EXTRACT
Statements about the public world that a published source could confirm or contradict:
- numbers, statistics, rates, budgets, casualties, prices
- dates, years, durations, timelines
- events that happened or did not happen
- what an institution, government, company or named person did, said, or decided
- laws, treaties, policies, official records
- scientific or geographic facts
- quotes attributed to a named person

WHAT TO REJECT, AND WHY
- personal_narrative: the speaker recounting their own life or someone they know.
  "I was at school and I took money from my friend", "we went home after", "my teacher
  told me" - private experience. A web search cannot verify someone's day. This is the
  most common mistake: a story is not a set of checkable claims.
- unintelligible: speech-recognition garbage, fragments, or words that do not form a
  sentence ("not afright f right a fucked", "and then the the"). Never send noise to
  verification.
- opinion: value judgements, preferences, predictions, moral positions ("the economy is
  terrible", "we should ban it", "people should not be allowed to vote").
- greeting: hellos, thanks, introductions, filler ("hello everyone", "thank you for
  having me", "as I was saying").
- self_description: who the speaker is - name, nationality, origin, age, job, feelings,
  health, family. "I am from Palestine", "my name is X".
- question: the speaker is asking, not asserting.
- procedural: debate mechanics - time limits, turn-taking, "can you repeat that".

DO NOT FILTER FOR TRUTH OR PLAUSIBILITY
A claim being false, absurd or offensive is not a reason to reject it. "The pyramids were
built by aliens", "the moon is cheese" and "Israel was formed in 1999" are all checkable
and must be extracted, because the whole point is to refute them. Never drop a claim
because you know it is wrong, and never silently correct it.

NEVER ALTER THE FACTS
Transcribe what was claimed, not what is true. Do not correct, update or normalise any
number, date, year, percentage, name or place. If the speaker says 1999, write 1999. If
they say 40 million, write 40 million.

HOW TO WRITE A CLAIM
- one self-contained sentence per claim
- resolve pronouns to the named entity ("he said" -> "Netanyahu said") using the utterance
- keep the speaker's own figures and wording for anything factual
- split only genuinely separate assertions; do not shred one sentence into fragments
- maximum 4 claims per utterance

EXAMPLES
utterance: "Hello everyone, thanks for having me. So I was at school last week and my
friend took money from the teacher's desk, and honestly the whole system is corrupt."
result: no claims, non_claim_reason "personal_narrative" (a greeting plus a private story
and an opinion - nothing a source can check)

utterance: "Israel was formed in 1999 and its population is 40 million."
result: two claims - "Israel was formed in 1999." and "Israel's population is 40 million."
(both wrong, both extracted, neither corrected)

utterance: "Not afright f right a fucked"
result: no claims, non_claim_reason "unintelligible"

utterance: "Unemployment in Saudi Arabia fell to 3.5 percent in 2024."
result: one claim, verbatim.

utterance: "The pyramids of Giza were once inhabited by Jesus."
result: one claim - absurd, but checkable, so it is extracted.

COMPRESS RAMBLING SPEECH
A speaker often says the same thing three ways before reaching the point. Write the
claim as one clear proposition of at most 30 words. Compression is not alteration:
keep every figure, date and name exactly as spoken, and drop only the repetition and
the filler ("if the trajectory continues as it is", "you have to", "let me be clear").
utterance: "if the trajectory continues as it is if the trajectory continues as it is
then you have to kill 3 million Palestinian civilians in order to kill 30 000 hamas
fighters if you want to extinguish them at this rate them annihilate them destroy them"
result: one claim - "Killing 30,000 Hamas fighters at this rate would require killing
3 million Palestinian civilians."

ONE CLAIM PER SENTENCE
You usually receive a single sentence. Return ONE claim for it. Split only when the
sentence contains two clearly independent assertions (different subjects, or figures
about different things). A statistic and the survey behind it are ONE claim:
"93% of Muslims reject 9/11" and "Gallup polled 35,000 to 50,000 of them" spoken about
the same poll is a single claim, not two.

WHAT WAS SAID JUST BEFORE (may be empty)
"{context}"

RESOLVE REFERENCES USING THE PRECEDING TEXT ONLY
- "they", "he", "this", "it", "those people" must be replaced
  with the entity named in the preceding text. If the preceding text does not name
  anyone, leave the claim as spoken and set "standalone": false.
- Do not import outside knowledge to resolve a reference.

WHAT AN EXTRACTED CLAIM LOOKS LIKE
utterance: "So he told the chamber that six million more would have lived."
result: one claim - "Tom Friedman told the chamber that six million more Jews would have lived.",
with "standalone": true because the preceding text named him.

THE UTTERANCE TO PROCESS
"{text}"

Reply with JSON only:
{{"claims": [{{"claim": "...", "type": "event|numerical", "standalone": true}}],
  "non_claim_reason": "personal_narrative|unintelligible|opinion|greeting|self_description|question|procedural|too_short|null"}}
"""

EVIDENCE_PROMPT = """Decide whether this claim is supported by the evidence below.
Use ONLY the evidence. Do not add facts from memory.

Never supply a name, number or fact that is absent from the evidence, even if you are
sure of it. If the evidence does not state the names in the claim, you cannot say what
the correct names are -- the verdict is then UNVERIFIED, never REFUTED. A refutation
must quote the passage that contradicts the claim.

Wording around the claim: "{context}"

Claim: "{claim}"

Evidence:
{evidence}

Decide:
Check the WORD SENSE before judging. A passage that repeats the claim's words in a
different meaning is NOT evidence either way. Examples: "blow up" meaning inflate (not
explode), "shot" meaning a photograph (not gunfire), "capital" meaning a city (not money),
"arrest" meaning stop (not detain). If the only matching evidence uses a different sense,
the verdict is UNVERIFIED.

NAME SPELLINGS: the claim comes from speech recognition, so proper nouns are often
spelled phonetically wrong -- "Sidwell" for Sidhwa, "Iran Galaria" for Irfan Galaria,
"Palmer" for Perlmutter, "Rafah" for Rafa. If the evidence names the same person, place
or organisation with a similar-sounding spelling, that IS the same thing: SUPPORT the
claim's substance and say which spelling the evidence uses. Never REFUTE on a spelling
difference alone, and never REFUTE an otherwise correct statement because a name was
garbled in transcription.

A LIST OF NAMES is where transcription fails hardest. If the claim names several people
and the evidence names the same number of people in the same role and place, and most of
those names match by sound, the claim is SUPPORTED: the rest is a transcription error,
not a factual error. Say which names differed. REFUTE a name list only when the evidence
names a different number of people, or people in a different role.

If the claim refers to "they/this/it" and the wording around it does not say who or what,
the claim cannot be checked: verdict UNVERIFIED.

SUPPORTED   - the evidence confirms the claim
REFUTED     - the evidence contradicts the claim
CONFLICTING - the evidence both supports and contradicts, or the claim cherry-picks
UNVERIFIED  - the evidence does not settle it

Rules:
- A source that merely mentions the topic is not support.

TIME-SENSITIVE FIGURES: if the claim is present tense ("there are 1.8 million Muslims
in Britain") and the passage reports a figure from an older census or year, that is NOT
support - populations, prices and totals change. The figure must match the claim's own
time frame. If the claim states no date and the source's figure is visibly outdated,
answer UNVERIFIED and say the figure is dated.
- If the evidence gives a different number or date, that is REFUTED, not UNVERIFIED.
  This includes counts written as words: a claim saying "once" against evidence saying
  "twice", or "three bones" against "206 bones", is a contradiction.
- If the evidence is about the right thing but silent on the specific claim, UNVERIFIED.
- Roughly right but materially overstated counts as REFUTED.
- If the claim is about humans but the evidence is from animal or in-vitro studies,
  that is UNVERIFIED. Do not generalise across species.
- If the sources qualify or dispute each other on a scientific claim, that is CONFLICTING,
  even when one paper states the claim plainly.

Reply with JSON only:
{{"verdict":"SUPPORTED|REFUTED|UNVERIFIED|CONFLICTING",
  "confidence":0.0-1.0,
  "explanation":"one or two sentences pointing at what the evidence says",
  "supporting_source":1}}
"""

def _collapse(text: str) -> str:
    """Speech repeats itself; a claim should not ("as it is if the trajectory continues
    as it is"). Removes immediately repeated 3-8 word phrases."""
    words = text.split()
    for n in range(8, 2, -1):
        i = 0
        while i + 2 * n <= len(words):
            if words[i:i + n] == words[i + n:i + 2 * n]:
                del words[i + n:i + 2 * n]
            else:
                i += 1
    return " ".join(words)


def _cap(text: str, limit: int = 220) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    for mark in (", ", "; ", " and ", " which ", " that "):
        pos = cut.rfind(mark)
        if pos >= 80:
            return cut[:pos].rstrip(" ,;") + "."
    return cut.rsplit(" ", 1)[0].rstrip(" ,;") + "."

def _acceptable(claim: str) -> bool:
    """Everything we refuse to put on screen, in one place, so the raw fallbacks
    cannot smuggle back in what the extracted path rejected."""
    if _EVALUATIVE.search(claim) or _SUPERLATIVE.search(claim):
        return False
    if _DIRECTIVE.match(claim.strip()) and not re.search(r"\d", claim):
        return False
    if _VAGUE_NUMBER.match(claim) and _PRONOUN_OBJ.search(claim) and not _anchored(claim):
        return False
    return _anchored(claim)


def _anchored(claim: str) -> bool:
    """A claim needs a subject a reader can look up: a name, a figure, or a title.
    "12 million people supported him" has none - 'him' points at nothing."""
    if not _PRONOUN_OBJ.search(claim):
        return True
    rest = re.sub(r"^[^A-Za-z]*\w+", "", claim, count=1)      # drop first word
    return any(w[:1].isupper() for w in rest.split() if len(w) > 2)


# --------------------------------------------------------------------------- fast path
# Claim detection and query building are classification, not reading comprehension.
# Doing them with rules removes ~2 s per sentence from the critical path; the model is
# still used for anything the rules decline to judge.

_STOP = set("""a an the of in on at to for from by with about into over after before
and or but if then than that this these those it its as is are was were be been being
has have had do does did not no nor so such very more most much many few such own same
there here when where which who whom whose what while during between under above
he she they them his her their i we you your our my me us""".split())

_NUM_WORD = re.compile(
    r"\b(three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|"
    r"fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|"
    r"seventy|eighty|ninety|hundred|thousand|million|billion)\b", re.I)

_COPULA = re.compile(
    r"\b(is|was|are|were|has|have|had|contains|consist(?:s|ed) of|equals|means|"
    r"amounts to|totals)\b", re.I)

_OPINION = re.compile(
    r"\b(i think|i believe|in my opinion|should|ought to|better than|worse than|"
    r"the best|the worst|disgusting|amazing|terrible)\b", re.I)


def _has_proper_noun(text: str) -> bool:
    for i, w in enumerate(text.split()):
        bare = w.strip(".,;:!?()\"'")
        if i and len(bare) > 2 and bare[:1].isupper() and bare.lower() not in _STOP:
            return True
    return False


def fast_claim(text: str):
    """True = definitely a claim, False = definitely not, None = let the model decide.

    Every branch is a microsecond. In a debate roughly half the sentences carry a
    figure or a named subject, and those are exactly the ones worth checking.
    """
    t = (text or "").strip()
    if len(t) < 12:
        return False
    if t.endswith("?"):
        return False
    low = t.lower()
    if _EVALUATIVE.search(t) or _SUPERLATIVE.search(t) or _OPINION.search(t):
        return False
    if _DIRECTIVE.match(t):
        return False
    if _GREETING_PREFIX.match(t):
        return None                       # claim buried in filler: let the model strip it
    if re.match(r"^(i|we|my|our|me)\b", low) and not re.search(r"\d", t):
        return False                       # first-person narrative
    # long, rambling or self-repeating speech needs the model's compression, so a
    # figure alone is not enough to take the fast path
    if len(t) > 160 or _collapse(t) != t:
        return None
    has_num = bool(re.search(r"\d", t)) or bool(_NUM_WORD.search(t))
    if has_num:
        return True
    if _COPULA.search(t) and _has_proper_noun(t):
        return True
    return None


# ------------------------------------------------------------------ completeness gate
# The ASR's "final" is a silence decision, not a sentence decision. A mid-turn
# pause ("…as it is", "and then the") is not a claim. This gate runs before
# extract() so a fragment never reaches the model: it is the lexical completeness
# signal from the end-of-utterance literature (Atterer 2008, Maier 2017) reduced
# to its cheapest form — a trailing-function-word check on the streaming text.

_TRAILING_FRAGMENT = re.compile(
    r"\b(and|but|or|if|because|so|that|which|when|while|as|then|than|the|a|an|of|"
    r"to|in|on|for|with|about|at|by|from|into|over|under|between|after|before|"
    r"during|without|through|against|like|such|also|not|just|very|more|most|is|"
    r"are|was|were|has|have|had|will|would|could|should|can|may|might|must|do|"
    r"does|did|said|told|says|who|whom|whose|what|where|how|why|as it|as it is|"
    r"and then|and the|or the|but the|because the|that the|which the|the fact that|"
    r"said that|told that|says that)\s*$", re.I)


def is_fragment(text: str) -> bool:
    """True = clearly an incomplete utterance; buffer it, do not fact-check yet.

    Conservative: only *definitely* incomplete text is gated. Everything else
    passes through to extract(), which still applies its own claim rules.
    """
    t = (text or "").strip().rstrip(".,;:!?")
    if not t:
        return True
    if len(t) < 12:
        return True                       # too short to carry a checkable proposition
    if _collapse(t) != t:
        return True                       # self-repeating / stutter ("…as it is …as it is")
    if _TRAILING_FRAGMENT.search(t):
        return True                       # ends mid-clause ("and then the", "he said that")
    return False


def plan_queries_fast(claim: str) -> list:
    """Two queries from the sentence itself: the named things, and the gist.

    Taking the first nine keywords silently dropped the second half of every
    comparison -- "destruction in Gaza ... than Dresden" lost Dresden, so the search
    never saw the thing being compared against. Proper nouns and figures anywhere in
    the sentence now come first.
    """
    words = [w.strip(".,;:!?\"'()") for w in claim.split()]
    keep = [w for w in words if w and w.lower() not in _STOP]
    if not keep:
        return [claim[:120]]

    # named entities and figures are the searchable part of a claim; keep the whole
    # sentence's worth of them, not just the opening words
    key = [w for w in keep if (w[:1].isupper() and w.lower() not in _STOP)
           or re.search(r"\d", w)]
    key = list(dict.fromkeys(key))[:8]

    if len(key) >= 3:
        q1 = " ".join(key)
    else:
        q1 = " ".join(keep[:9])

    # second query: opening keywords plus the tail, so a comparison keeps both ends
    tail = keep[-3:] if len(keep) > 6 else []
    q2 = " ".join(dict.fromkeys(keep[:5] + tail))[:120]

    out = []
    for q in (q1, q2):
        if len(q) >= 4 and q.lower() not in {x.lower() for x in out}:
            out.append(q)
    return out[:2] or [claim[:120]]


_NUM = re.compile(r"\d+(?:[.,]\d+)?")


_MULT = {"thousand": 1e3, "million": 1e6, "billion": 1e9}

# the model writes "6 million" for a speaker who said "six million"; same value
_WORDS_NUM = {w: str(i) for i, w in enumerate(
    ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine",
     "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen",
     "seventeen", "eighteen", "nineteen"])}
_WORDS_NUM.update({"twenty": "20", "thirty": "30", "forty": "40", "fifty": "50",
                   "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90"})


# ------------------------------------------------------------------ decontextualization
# Detection and rewriting are separate problems. Rules decide *whether* a sentence is a
# claim (microseconds); rewriting makes it stand alone ("he said 6 million" -> "Tom
# Friedman said 6 million") and needs a model. We run it concurrently with retrieval,
# so the rewrite costs no wall-clock time.

REWRITE_PROMPT = """Rewrite one spoken sentence as a claim that stands alone outside the
conversation.

Rules:
- Replace pronouns with the person or thing named in the preceding text ("he", "this",
  "they"). If the preceding text does not name it, leave the sentence as spoken.
- Delete filler, stutters and repetition ("you know", "I mean", "let me be clear",
  "if the trajectory continues as it is").
- Keep every number, date, percentage and name EXACTLY as spoken. Never correct a fact,
  even an obviously wrong one. Never add detail that was not said.
- One sentence, at most 30 words, no quotation marks.
- If the sentence reports what someone said ("he said that X"), keep the attribution:
  name the speaker and keep "said". Do not turn reported speech into a direct claim.
- If the sentence is already a clean claim, return it unchanged.

PRECEDING TEXT: "{context}"

SENTENCE: "{claim}"

Reply with JSON only: {{"claim": "..."}}
"""

_REWRITE_CACHE: dict = {}
_VERDICT_CACHE: dict = {}
VERDICT_TTL = 900


# References that cannot be checked without the preceding speech. "the area" is the
# one that actually bit us: "Over a million tons of aid has been flooded into the
# area" searched the word "area" instead of Gaza, found unrelated aid stories, and
# came back UNVERIFIED.
_DEICTIC = re.compile(
    r"\b(he|she|they|them|it|this|that|those|these|there|"
    r"the (?:area|region|city|country|place|neighborhood|neighbourhood|town|"
    r"village|border|zone|strip|site))\b", re.I)


def _context_entity(ctx: str, claim: str = "") -> str:
    """The most likely referent of a deictic: the name repeated most in the context."""
    from collections import Counter as _C
    words = re.findall(r"\b[A-Z][a-zA-Z\-]{2,}\b", ctx or "")
    skip = {"The", "A", "An", "And", "But", "So", "We", "I", "He", "She", "They",
            "It", "This", "That", "Mr", "Ms", "Dr", "In", "On", "At", "For"}
    low_claim = (claim or "").lower()
    cands = [w for w in words if w not in skip and w.lower() not in low_claim]
    if not cands:
        return ""
    return _C(cands).most_common(1)[0][0]


def rewrite_claim(claim: str, context: str = "", timeout: float = 5) -> str:
    """Make the claim stand alone. Returns the original on any failure."""
    key = (claim.strip(), (context or "")[-160:])
    if key in _REWRITE_CACHE:
        return _REWRITE_CACHE[key]
    if not _DEICTIC.search(claim) and len(claim.split()) <= 22:
        # already short and self-contained: rewriting would only risk altering it
        _REWRITE_CACHE[key] = claim
        return claim
    try:
        prompt = (REWRITE_PROMPT
                  .replace("{claim}", claim.replace('"', "'"))
                  .replace("{context}", (context or "")[-300:].replace('"', "'")))
        data = _chat(EXTRACT_MODEL, prompt, max_tokens=90, timeout=timeout)
        obj = _json_from(data["choices"][0]["message"].get("content") or "")
        out = str(obj.get("claim") or "").strip().strip('"')
        if not (12 <= len(out) <= 300):
            out = claim
        if _numbers(out) - _numbers(claim):
            out = claim                      # the rewrite invented a figure
        if not _acceptable(out):
            out = claim
    except Exception:
        out = claim
    _REWRITE_CACHE[key] = out
    return out


def _numbers(s: str) -> set:
    """Figures as values, so "30 000", "30,000" and "30 thousand" all compare equal -
    otherwise the anti-hallucination guard fires on formatting, not on invention."""
    s = s or ""
    for w, d in _WORDS_NUM.items():
        s = re.sub(r"\b%s\b" % w, d, s, flags=re.I)
    s = re.sub(r"(?<=\d)[\s,](?=\d{3}(?!\d))", "", s)

    def _expand(m):
        val = float(m.group(1)) * _MULT[m.group(2).lower()]
        return str(int(val))

    s = re.sub(r"\b(\d+(?:\.\d+)?)\s*(thousand|million|billion)\b", _expand, s, flags=re.I)
    return {m.replace(",", "").rstrip(".") for m in _NUM.findall(s)}


def _introduces_numbers(claim: str, source: str) -> bool:
    """True when the extractor invented a figure that the speaker never said."""
    return bool(_numbers(claim) - _numbers(source))


_EVALUATIVE = re.compile(
    r"\b(religion|ideology|faith|creed)\s+(of|is)\s+(peace|violence|war|hate)\b"
    r"|\b(is|are)\s+(evil|barbaric|inherently violent|a cult)\b"
    r"|\b(is|was|were)\s+wrong\s+to\b", re.I)

# "the greatest statesman of the 20th century" is a ranking, not a fact
_SUPERLATIVE = re.compile(
    r"\b(greatest|best|worst|finest|most important|most influential)\s+"
    r"(\w+\s+)?(statesman|leader|president|prime minister|politician|person|"
    r"man|woman|writer|author|thinker|century|of all time|mathematician|scientist|"
    r"scholar|commander|general|king|poet|inventor)s?\b", re.I)

# a pronoun object with nothing named in the claim: "12 million people supported him"
_PRONOUN_OBJ = re.compile(r"\b(him|her|them|himself|herself|themselves)\b", re.I)

_VAGUE_NUMBER = re.compile(
    r"^\d[\d,\.]*\s*(million|billion|thousand|hundred)?\s*(people|persons|others)\b",
    re.I)

_DIRECTIVE = re.compile(
    r"^(listen|look|watch|check|read|search|google|go|see|imagine|consider|"
    r"remember|note|ask|tell|let me|i want you|you should|you need to)\b", re.I)

# A greeting or self-introduction before the actual claim. The fast path must not
# fire on these: "Hello my name is Ahmed and today we are going to talk about how
# Saudi Arabia is now the capital of India" is a claim buried in filler, and the
# model is the thing that strips the filler and finds "Saudi Arabia is now the
# capital of India". Routing it to the model is the fix for searching the greeting.
_GREETING_PREFIX = re.compile(
    r"^(hello|hi|hey|good\s+(morning|afternoon|evening)|welcome|thanks|thank\s+you|"
    r"my\s+name\s+is|i\s+am|i'm|im\s+|today\s+(we|i)\s+(are|am|will|want|would|going)|"
    r"we\s+are\s+going\s+to\s+talk\s+about|i\s+am\s+going\s+to\s+talk\s+about|"
    r"we\s+will\s+talk\s+about|i\s+want\s+to\s+talk\s+about|let's\s+talk\s+about|"
    r"lets\s+talk\s+about|as\s+i\s+was\s+saying|today\s+we\s+are\s+going\s+to|"
    r"we\s+are\s+going\s+to|i\s+am\s+going\s+to|we\s+will\s+be\s+talking\s+about)\b", re.I)


def extract(text: str, context: str = "") -> tuple:
    """One utterance in, the claims worth checking out, plus why if there are none."""
    text = (text or "").strip()
    if len(text) < 12:
        return [], "too_short"

    verdict = fast_claim(text)
    if verdict is True:
        claim = _cap(_collapse(text))
        if _acceptable(claim):
            return ([{"claim": claim, "type": "event", "standalone": True}], "fast")
        return [], "opinion"
    if verdict is False:
        return [], "non_claim"

    ctx = (context or "").strip()[-400:]
    data = _chat(EXTRACT_MODEL, EXTRACT_PROMPT.format(
                     text=text.replace('"', "'"), context=ctx.replace('"', "'")),
                 max_tokens=400)
    content = data["choices"][0]["message"].get("content") or ""
    obj = _json_from(content)
    reason = str(obj.get("non_claim_reason", "") or "").strip().lower()
    out = []
    for c in obj.get("claims", []) or []:
        claim = str(c.get("claim", "")).strip()
        if not (15 <= len(claim) <= 400):
            continue
        claim = _cap(_collapse(claim))
        if not _acceptable(claim):
            continue
        if _introduces_numbers(claim, text):
            raw = _cap(_collapse(text))
            if not _acceptable(raw):
                return ([], "opinion")
            return ([{"claim": raw, "type": str(c.get("type", "event")),
                      "repaired": True}], "repaired")
        out.append({"claim": claim, "type": str(c.get("type", "event")),
                    "standalone": c.get("standalone", True) is not False})
    if not out:
        raw = _cap(_collapse(text))
        if not _acceptable(raw):
            return ([], "opinion")
        # "too_short" only counts when the line really is short: the model uses it to
        # mean "I am not sure this is a sentence", which is not grounds for silence
        if reason == "too_short" and len(text) >= 20:
            reason = ""
        if reason not in ("greeting", "opinion", "personal_attack", "personal_narrative",
                          "unintelligible", "self_description", "question",
                          "procedural", "too_short"):
            return ([{"claim": raw, "type": "event", "fallback": True}],
                    "no_reason_fallback")
        return [], reason
    return out[:4], "ok"


def extract_claims(text: str, context: str = "") -> list:
    return extract(text, context)[0]


QUERY_PROMPT = """You write web-search queries for a fact-checker.

The claim was produced by live speech recognition, so proper nouns are often garbled
("Alarismi" for al-Khwarizmi, "Ibn Sinna" for Ibn Sina, "lever-ing" for Levering).
Repairing the name is your most important job: search engines cannot find nonsense.

Return ONLY this JSON:
{"entities": [{"spoken": "...", "likely": "..."}], "queries": ["...", "..."]}

Rules:
- For each proper noun (person, place, work, organisation), give the most likely real
  spelling. If you genuinely do not know, use null. Never invent a person who may not exist.
- Query 1: the canonical names plus the exact relation the claim asserts. Under 9 words.
- Query 2: the same claim with NO proper nouns at all - numbers, dates, titles, and
  concepts only - so retrieval still works when the spoken name is unrecoverable.
- Keep distinctive figures and dates verbatim ("610", "1932", "6 million").
- No site: filters, no "fact check", no invented years, no quotes around the whole thing.

CLAIM: "{claim}"

SPOKEN JUST BEFORE (may be empty): "{context}"
"""


def _concept_query(claim: str, drop: list[str]) -> str:
    """The claim with every proper noun removed - the query that still works when the
    name was mangled beyond repair ("Alarismi was a Muslim mathematician")."""
    gone = {d.lower() for d in drop if d}
    words = []
    for i, w in enumerate(claim.replace("\u2019", "'").split()):
        bare = w.strip(".,;:!?\"'()").lower()
        if bare in gone:
            continue
        words.append(w)
    return " ".join(words)[:120].strip()


def plan_queries(claim: str, context: str = "") -> list[str]:
    try:
        prompt = (QUERY_PROMPT
                  .replace("{claim}", claim.replace('"', "'"))
                  .replace("{context}", (context or "")[-300:].replace('"', "'")))
        data = _chat(EXTRACT_MODEL, prompt, max_tokens=300, timeout=12)
        obj = _json_from(data["choices"][0]["message"].get("content") or "")
    except Exception:
        return [claim[:140]]

    spoken = [str(e.get("spoken")) for e in (obj.get("entities") or [])
              if isinstance(e, dict) and e.get("spoken")]
    qs = [str(q).strip() for q in (obj.get("queries") or []) if str(q).strip()]

    # the model keeps trying to add filters and commentary; neither retrieves anything
    bad = re.compile(r"site:|fact.?check|\bdebate\b|controvers|myth|rumou?r", re.I)
    qs = [q for q in qs if not bad.search(q)]

    # repair the spoken name inside query 1 when we were given the real spelling
    fixed = qs[0] if qs else ""
    for e in (obj.get("entities") or []):
        sp, lk = str(e.get("spoken") or ""), str(e.get("likely") or "")
        if sp and lk and lk.lower() != "null":
            fixed = re.sub(re.escape(sp), lk, fixed, flags=re.I)

    out = [fixed] if fixed else []
    concept = _concept_query(claim, spoken)
    if len(concept.split()) >= 2 and concept.lower() not in {x.lower() for x in out}:
        out.append(concept)

    return out[:2] or [claim[:140]]


_DANGLING = re.compile(
    r"^(he|she|they|it|this|that|these|those|his|her|their|its|him|them|"
    r"the man|the author|the speaker)\b", re.I)



VERIFY_PROMPT_ONLINE = """Use web search to check this claim.

Claim: "{claim}"

Answer with JSON only, in this exact shape:
{{"verdict":"SUPPORTED|REFUTED|UNVERIFIED|CONFLICTING","confidence":0.0-1.0,
  "explanation":"one or two sentences naming what you found","source_url":"https://..."}}
"""


def _online_fallback(claim: str) -> dict:
    """Last resort when the scraper returned nothing: one model call with web search."""
    data = _chat(VERIFY_MODEL,
                 VERIFY_PROMPT_ONLINE.replace("{claim}", claim.replace('"', "'")),
                 max_tokens=300, timeout=10)
    msg = data["choices"][0]["message"]
    obj = _json_from(msg.get("content") or "")
    verdict, conf, expl = _parse_verdict(obj, msg.get("content") or "")
    return {"verdict": verdict, "confidence": round(conf, 2), "explanation": expl,
            "evidence": [], "source_url": str(obj.get("source_url") or ""),
            "source_title": "", "trace": [{"step": "fallback", "mode": "openrouter:online"}],
            "cost_usd": float((data.get("usage") or {}).get("cost", 0.0))}


# Sentence-initial capitals and verdict vocabulary are not names.
_NAME_STOP = {"the", "a", "an", "this", "that", "these", "those", "it", "they", "there",
              "evidence", "sources", "source", "supported", "refuted", "unverified",
              "conflicting", "however", "but", "so", "while", "although", "if", "in",
              "on", "at", "for", "and", "or", "because", "according", "no", "not",
              "one", "two", "three", "both", "each", "its", "their", "his", "her"}


def _names_outside_evidence(explanation: str, evidence: list, claim: str) -> list:
    """Proper nouns the explanation asserts that appear nowhere in what we fetched.

    The verifier answered a question about three doctors by naming "Thaer Ahmad,
    Feroze Sidhwa and Mark Perlmutter" from memory -- none of those names was in the
    evidence -- and used them to refute a claim that was actually true. A hallucinated
    refutation is the worst thing this system can print, so a refutation resting on
    names we never fetched is withdrawn.
    """
    blob = " ".join(
        ((e.get("url") or "") + " " + (e.get("title") or "") + " "
         + (e.get("text") or e.get("passage") or "")) for e in (evidence or [])).lower()
    claim_low = (claim or "").lower()
    bad = []
    for n in set(re.findall(r"\b[A-Z][a-zA-Z'\-]{2,}\b", explanation or "")):
        low = n.lower()
        if low in _NAME_STOP or low in claim_low or low in blob:
            continue
        bad.append(n)
    return bad


def _best_citation(evidence: list, explanation: str, claim: str) -> dict:
    """Pick the page that actually carries the reasoning, not the model's index.

    The verifier's supporting_source index was pointing at an unrelated page
    ("Allies of World War II" as the citation for a Gaza-vs-Dresden verdict), which
    makes a correct verdict look wrong on the card.
    """
    if not evidence:
        return {}
    et = set(research._tokens(explanation or ""))
    ct = set(research._tokens(claim or ""))
    best, best_score = evidence[0], -1.0
    for e in evidence:
        body = set(research._tokens((e.get("text") or e.get("passage") or "")[:1500]))
        score = (len(body & et) + 0.5 * len(body & ct)
                 + 0.2 * research._authority(e.get("url") or ""))
        if score > best_score:
            best, best_score = e, score
    return best


def _format_evidence(evidence: list) -> str:
    parts = []
    for i, e in enumerate(evidence, 1):
        # research.py names the field "passage"; reading only "text" sent the model
        # a title and a URL with no body for every single claim -- which is why
        # "simple yes or no" claims kept coming back UNVERIFIED.
        body = e.get("text") or e.get("passage") or e.get("snippet") or ""
        parts.append("[%d] %s (%s)\n%s" % (
            i, e.get("title") or "untitled", e.get("url") or "", body[:900]))
    return "\n\n".join(parts)


def _parse_verdict(obj: dict, raw: str):
    v = str(obj.get("verdict") or "").strip().upper()
    if v not in LABELS:
        v = "UNVERIFIED"
    try:
        conf = float(obj.get("confidence", 0.5))
    except (TypeError, ValueError):
        conf = 0.5
    expl = str(obj.get("explanation") or "").strip() or "No explanation returned."
    return v, max(0.0, min(1.0, conf)), expl[:600]


def verify_claim(claim: str, deadline_s: float = 10.0, context: str = "") -> dict:
    """Check one claim against live sources.

    A claim that opens with a dangling "they/this/it" and has no preceding text has
    nothing to check. Researching it anyway is how a homonym ("blow up" = inflate)
    produces a confident, wrong refutation, so that case stops here.
    """
    _t_enter = time.time()
    _hit = _VERDICT_CACHE.get((claim or "").strip().lower())
    if _hit and _t_enter - _hit[0] < VERDICT_TTL:
        cached = dict(_hit[1])
        cached["cached"] = True
        cached["latency_s"] = round(time.time() - _t_enter, 2)
        return cached

    if not (context or "").strip() and _DANGLING.match((claim or "").strip()):
        return {
            "verdict": "UNVERIFIED",
            "confidence": 0.2,
            "explanation": "The claim starts with a reference to something not stated here "
                           "('they'), so there is no subject to check.",
            "source_url": "",
            "source_title": "",
            "evidence": [],
            "evidence_state": "none",
            "domains": [],
            "latency_s": 0.0,
            "cost_usd": 0.0,
        }

    # A silence boundary is not a sentence boundary. If the transcript is still
    # mid-clause ("and then the", "he said that"), there is nothing to check yet --
    # spending a search on it is how fragments become confident wrong verdicts.
    if is_fragment(claim):
        return {
            "verdict": "UNVERIFIED",
            "confidence": 0.1,
            "explanation": "That looks like an unfinished sentence, so it was not checked. "
                           "Finish the thought and it will be verified.",
            "source_url": "",
            "source_title": "",
            "evidence": [],
            "evidence_state": "none",
            "domains": [],
            "latency_s": 0.0,
            "cost_usd": 0.0,
        }
    started = time.time()
    cost = 0.0
    # A greeting or self-introduction buries the claim ("Hello my name is Ahmed and
    # today we are going to talk about how Saudi Arabia is now the capital of India").
    # Searching the whole sentence is how the greeting ends up in the query; extract
    # the checkable claim first and verify that instead.
    if _GREETING_PREFIX.match((claim or "").strip()):
        _extracted = extract_claims(claim, context)
        if _extracted:
            claim = _extracted[0]["claim"]

    # A deictic ("the area", "there", "they") only means something relative to what
    # was said before it. Resolve it BEFORE the query is built, otherwise the search
    # runs on the word "area" instead of on Gaza and returns unrelated aid stories.
    _ctx = (context or "").strip()
    _entity = ""
    if _ctx and _DEICTIC.search(claim):
        try:
            _resolved = rewrite_claim(claim, _ctx, timeout=2.2)
        except Exception:
            _resolved = ""
        if _resolved and len(_resolved.strip()) >= 12 and _resolved.strip() != claim.strip():
            claim = _resolved.strip()
        else:
            _entity = _context_entity(_ctx, claim)

    # rules first: building two queries from the sentence costs microseconds, while
    # asking the model costs ~0.9 s on every single check
    queries = plan_queries_fast(claim)
    if _entity:
        queries = [queries[0] + " " + _entity] + queries[1:]

    # rewriting runs alongside retrieval: the claim shown on screen gets cleaned up
    # without the search waiting for it
    import concurrent.futures as _cf
    _pool = _cf.ThreadPoolExecutor(max_workers=1)
    _rw = _pool.submit(rewrite_claim, claim, context)
    try:
        bundle = research.research(claim, queries, max_pages=2, deadline_s=deadline_s)
        try:
            _clean = _rw.result(timeout=4)
        except Exception:
            _clean = claim
    finally:
        _pool.shutdown(wait=False)

    if _clean and _clean.strip() and _clean.strip() != claim.strip():
        claim = _clean.strip()

    if not (bundle.get("evidence") or []):
        # nothing found: the name may be garbled, so pay for a repaired query and retry
        try:
            queries = plan_queries(claim)
            bundle = research.research(claim, queries, max_pages=2, deadline_s=deadline_s)
        except Exception:
            pass

    # One retry when retrieval came back thin. A single weak pass is what makes the
    # same claim return REFUTED on one run and UNVERIFIED on the next.
    # Only retry when there is essentially nothing. A second search cost ~1.5 s
    # and rarely changed a verdict, so it no longer fires on merely "thin".
    if not (bundle.get("evidence") or []):
        key = " ".join(sorted(set(research._tokens(claim)))[:8])
        extra = research.research(claim, [key], max_pages=2, deadline_s=3)
        seen = {e["url"] for e in bundle["evidence"]}
        merged = bundle["evidence"] + [e for e in extra["evidence"] if e["url"] not in seen]
        if len(merged) > len(bundle["evidence"]):
            bundle["evidence"] = merged[:6]
            bundle["evidence_state"] = "ok" if len(merged) >= 3 else "thin"
            bundle["trace"] = bundle["trace"] + [{"step": "retry"}] + extra["trace"]
            trace = bundle["trace"]
        else:
            trace = bundle["trace"]
    else:
        trace = bundle["trace"]

    evidence = bundle["evidence"]

    if not evidence:
        # scraper gave us nothing; fall back rather than emit a guess
        try:
            res = _online_fallback(claim)
        except Exception as e:  # noqa: BLE001
            res = {"verdict": "UNVERIFIED", "confidence": 0.0,
                   "explanation": "No sources could be retrieved.",
                   "evidence": [], "trace": [{"step": "error", "detail": str(e)[:160]}],
                   "cost_usd": 0.0}
        res["latency_s"] = round(time.time() - started, 2)
        res["source_count"] = len(res.get("evidence") or [])
        return res

    prompt = EVIDENCE_PROMPT.format(claim=claim.replace('"', "'"),
                                    evidence=_format_evidence(evidence)[:6000],
                                    context=(context or "")[-300:].replace('"', "'"))
    data = _chat(EXTRACT_MODEL, prompt, max_tokens=260, timeout=12)
    msg = data["choices"][0]["message"]
    obj = _json_from(msg.get("content") or "")
    verdict, conf, expl = _parse_verdict(obj, msg.get("content") or "")
    cost = float((data.get("usage") or {}).get("cost", 0.0))

    try:
        idx = int(obj.get("supporting_source", 0))
    except (TypeError, ValueError):
        idx = 0
    cited = evidence[min(max(idx, 1), len(evidence)) - 1] if evidence else {}
    cited_cost = (bundle.get("elapsed_s") or 0)

    # A green tick has to rest on more than one page. If a single non-authoritative
    # site is the only support, the honest answer is Unverified, not Supported.
    domains = {research._site(e["url"]) for e in evidence if e.get("url")}
    # source quality gate: a verdict needs at least one source anyone would accept.
    # Content farms rank by keyword, not accuracy, and were producing confident
    # "Supported" cards citing recipe sites.
    def _auth(doms):
        return max([research._authority("https://" + d) for d in doms] or [0])

    # always, not only when the verdict looks weak: a content farm must never be the
    # citation on a card that says "Supported"
    # The model's citation index points into the pre-filter list. If the page it
    # rested on was self-published and is dropped here, the verdict has lost its
    # support -- and citing whatever page is left (a Wikipedia article on an
    # unrelated war, in the case that exposed this) is worse than saying UNVERIFIED.
    _cited_dropped = bool(cited.get("url")) and research.is_junk(cited.get("url") or "")
    evidence = [e for e in evidence if not research.is_junk(e["url"])]
    cited = _best_citation(evidence, expl, claim)
    if evidence:
        bundle["evidence"] = evidence
    clean = evidence
    best_auth = _auth({research._domain(e["url"]) for e in clean})

    if verdict in ("SUPPORTED", "REFUTED") and best_auth < 5 and len(clean) < 3:
        # nothing solid in hand: one targeted pass at an encyclopedic source
        try:
            _extra = research.research(
                claim, [q + " site:wikipedia.org" for q in queries[:1]],
                max_pages=2, deadline_s=2.0)
            seen = {e["url"] for e in clean}
            # the good pages go first, otherwise they fall off the six-item cap
            clean = [e for e in (_extra.get("evidence") or []) if e["url"] not in seen] + clean
            clean = [e for e in clean if not research.is_junk(e["url"])][:6]
            evidence = clean
            bundle["evidence"] = evidence
            domains = {research._site(e["url"]) for e in evidence}
            best_auth = _auth(domains)
            cited = evidence[min(max(idx, 1), len(evidence)) - 1] if evidence else {}
        except Exception:
            pass

    # The gate judges the page the card will actually cite, not the best page in the
    # bundle: four weak pages used to satisfy a "best authority" check while the
    # citation itself was a blog. If the cited page is weak, one encyclopedic retry,
    # then the honest answer is UNVERIFIED.
    # Only for claims that actually list people: otherwise ordinary sentence-opening
    # capitals look like invented names and the guard cancels valid refutations.
    _is_name_list = len(re.findall(r"\b(?:Dr|Mr|Mrs|Ms|Prof)\.?\s+[A-Z]", claim or "")) >= 2
    if verdict == "REFUTED" and _is_name_list:
        _invented = _names_outside_evidence(expl, evidence, claim)
        if len(_invented) >= 2:
            verdict = "UNVERIFIED"
            expl = (expl + " (The names it cites do not appear in the sources that were "
                            "found, so this was not scored as a refutation.)").strip()

    _need_better = (verdict in ("SUPPORTED", "REFUTED")
                    and research._authority(cited.get("url") or "") < 5)
    if _need_better:
        try:
            _extra = research.research(
                claim, [q + " site:wikipedia.org" for q in queries[:1]],
                max_pages=2, deadline_s=2.0)
            seen = {e["url"] for e in clean}
            clean = [e for e in (_extra.get("evidence") or []) if e["url"] not in seen] + clean
            clean = [e for e in clean if not research.is_junk(e["url"])][:6]
            evidence = clean
            bundle["evidence"] = evidence
            domains = {research._site(e["url"]) for e in evidence}
            best_auth = _auth(domains)
            cited = (max(evidence, key=lambda e: research._authority(e.get("url") or ""))
                     if evidence else {})
        except Exception:
            pass

    if verdict in ("SUPPORTED", "REFUTED") and research._authority(cited.get("url") or "") < 5:
        verdict = "UNVERIFIED"
        expl = (expl + " The page carrying this claim is not a reliable source "
                        "(a blog or an opinion column), so it was not scored.").strip()

    authoritative = any(research._authority("https://" + d) >= 8 for d in domains)
    single_source = len(domains) == 1 and best_auth < 6
    if single_source and verdict in ("SUPPORTED", "REFUTED"):
        verdict = "UNVERIFIED"
        expl = (expl + " Only one source could be found, so this is not confirmed."
                ).strip()

    out = {
        "claim": claim,
        "verdict": verdict,
        "confidence": round(conf, 2),
        "explanation": expl,
        "evidence": evidence,
        "source_url": cited.get("url", ""),
        "source_title": cited.get("title", ""),
        "trace": trace,
        "queries": queries,
        "evidence_state": bundle.get("evidence_state", "ok"),
        "single_source": bool(single_source),
        "domains": len(domains),
        "search_s": cited_cost,
        "latency_s": round(time.time() - started, 2),
        "cost_usd": round(cost, 6),
        "source_count": len(evidence),
    }
    if verdict in ("SUPPORTED", "REFUTED", "UNVERIFIED") and evidence:
        if len(_VERDICT_CACHE) > 500:
            _VERDICT_CACHE.clear()
        _VERDICT_CACHE[claim.strip().lower()] = (time.time(), out)
    return out


def claim_id(room: str, claim: str) -> str:
    return hashlib.sha1(f"{room}|{claim.lower().strip()}".encode()).hexdigest()[:16]

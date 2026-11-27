# Live Debate Fact-Checker

A fact-checker for live debates. Speech goes in, verified claims appear on a shared
audience screen in a few seconds — each with a verdict and the source it rests on.

Two screens: an **operator** console the speaker uses and a **projector** screen the
audience watches. Two speakers can talk over each other in the same room.

![Operator console](ui-operator.png)

## How it works

```
browser mic (Web Speech API)
      │  ~0.9 s pause
      ▼
POST /api/utterance ──► claim detection  (rules, no model, ~0 ms)
      │                      │
      │                      ├─ not a claim → status chip, done
      │                      ▼
      │                 decontextualisation (small model, runs IN PARALLEL with search)
      │                      ▼
      │                 query building (rules) → DuckDuckGo via Trawl
      │                      ▼
      │                 read 2–3 pages, rank passages by rare-term overlap
      │                      ▼
      │                 verdict model + source-quality gate
      ▼
WebSocket fan-out ──► operator console + audience screen
```

Design decisions that matter if you change things:

- **Detection is rules, rewriting is a model.** Claim detection (`fast_claim` in
  `pipeline.py`) is a regex/keyword classifier — microsecond-fast. Decontextualisation
  ("he said X" → "Tom Friedman said X") needs the model, so it runs concurrently with
  retrieval and costs no wall-clock time.
- **Failing open.** Anything the extractor drops without a named reason gets checked
  anyway. Silence on a false claim is the worst outcome for a fact-checker.
- **Never alter the speaker's facts.** A rewrite that introduces a number not in the
  original is rejected (`_numbers` / `_introduces_numbers`).
- **Failures look like failures.** `⚠ Check failed` and `⌕ No sources` are distinct
  states. An outage must never render as "Unverified".
- **A verdict needs a credible source.** If only content farms are found, the claim is
  not scored; one targeted Wikipedia pass runs first.

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export OPENROUTER_API_KEY=sk-or-...        # required
# optional
export EXTRACT_MODEL=openai/gpt-4o-mini
export VERIFY_MODEL=openai/gpt-4o-mini:online

uvicorn server:app --host 0.0.0.0 --port 8099
```

Open `http://localhost:8099/`, pick a room code, and you get:

| Route | Who it's for |
|---|---|
| `/` | lobby — pick a room |
| `/op/<room>` | operator console (mic, transcript, checks) |
| `/screen/<room>` | audience projector |
| `/join/<room>` | second speaker's phone (cross-talk mode) |

**Cross-talk needs headphones.** Each speaker runs speech recognition in their own
browser; two phones in one room hear each other and duplicate claims. Per-room
de-duplication (`SEEN_TTL`, 900 s) credits whoever reaches the server first.

## Editing the UI

Everything visual lives in `static/`. No build step, no framework, no npm.

| File | What's in it |
|---|---|
| `static/app.css` | **the whole design system** — start here |
| `static/operator.html` | operator console markup + its JS |
| `static/audience.html` | projector screen markup + its JS |
| `static/index.html` | lobby |
| `static/join.html` | second-speaker join page |

The stylesheet opens with the token block. Change these and the whole app follows:

```css
--bg:#070a0f;  --panel:#0e151d;  --panel-2:#131c26;  --line:#1c2836;
--ink:#f1f6fb; --ink-2:#c3d2e0;  --muted:#8b9fb3;
--ok:#34d399;  --bad:#fb7185;  --warn:#fbbf24;  --mix:#c4b5fd;  --accent:#38bdf8;
--r-sm:9px; --r:13px; --r-lg:18px;
```

Verdict colours are `--ok` (supported), `--bad` (refuted), `--warn` (unverified),
`--mix` (conflicting), `--neutral` (no sources). Each has a `-bg` and `-line` variant
used by the badges — change all three or the cards will look patchy.

Two things that are easy to break:

- **WebSocket envelope.** Messages are `{type:"claim", item:{...}}` and
  `{type:"verdict", id, result}`. The claim's own `type` field is `claim_type`
  precisely because it once overwrote the envelope and the audience page silently
  dropped every card.
- **Badge precedence.** `it.verdict || (it.evidence_state === "none" ? "NOEVID" : "CHECKING")`
  — a real verdict must outrank "No sources".

Test pages render at 1920×1080 for the projector and 1440×900 for the console.

## Tests

```bash
python3 tests/test_pipeline.py          # 14 regression cases, no network
python3 tests/test_pipeline.py --verify # adds live checks (slow, costs tokens)
```

Every case in there is a bug that reached a live debate: self-descriptions scored as
facts, silently corrected years, absurd claims dropped as "not a claim", fragments
sent as separate claims, superlatives scored as verifiable.

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/utterance` | `{room, text, context}` → detect and queue claims |
| `POST /api/check` | force-check arbitrary text as one claim |
| `POST /api/presence` | register a speaker (cross-talk) |
| `GET /api/state/<room>` | full room state, used on page load |
| `POST /api/clear` | clear the room |
| `WS /ws/<room>` | live claim/verdict fan-out |

## Performance notes

Measured on a small VPS with the browser-based fetcher serialising requests:

- claim detection: **~0 ms** (rules)
- typical card: **2–6 s** solo, up to ~15 s when several land at once
- repeated claim: **0 s** (verdict cache, 900 s)
- ceiling is the fetcher, not the model — 2–3 concurrent checks saturate it

If you raise `MAX_CHECKS` in `server.py`, checks queue and everything slows down.
Lowering page/search budgets speeds cards up but weakens verdicts on claims that need
a correction from a second source.

## Known limits

- Contested facts (which river is longest) may come back Supported from one page.
- Multi-step arithmetic claims ("at this ratio you'd need 3 million") are Unverified —
  nothing in a search index confirms a hypothetical.
- ASR mangles names; the query planner repairs common ones, otherwise a proper-noun-free
  fallback query runs.
- Verdict can flip between runs when retrieval finds different pages.

## License

MIT — see LICENSE.

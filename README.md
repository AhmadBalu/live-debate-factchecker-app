# Live Debate Fact Checker — working app

A running system, not a mockup. Speech goes in, verified claims come out on an audience screen.

```
browser speech recognition  →  claim extraction  →  agentic web research  →  verdict + sources
        (operator page)            (LLM)              (Trawl/Camoufox)        (audience page)
```

## Two modes, same pipeline

The lobby opens either console for the same room:

**No names** — `/op/<room>?mode=anon` (default). Both debaters share one microphone; claims are
checked and displayed with no attribution at all. The audience sees a single feed.

**With names** — `/op/<room>?mode=named`. Identical checking, but every claim is tagged to the
speaker holding the mic. Add the second debater with **+ Speaker**, switch with the chips or the
**1 / 2** keys, and the audience screen splits into a column per debater.

Only the payload differs: named mode sends `speaker`, anonymous mode omits it. The server treats
attribution as optional, so both share the same extraction, retrieval and verification code.

## Checking never waits for a pause

Text is released **one complete sentence at a time**: the console waits for a `.` `?` or `!`
followed by a space, and never cuts inside a word or clause. Overlap is passed as a separate
`context` field rather than inside the text, so a claim is never duplicated and never arrives
as a fragment like "a was born in 1932". A run-on with no punctuation is released at a word
boundary once it passes 260 characters, and stopping the mic flushes the remainder. Two people
can interrupt and talk over each other indefinitely — checking continues throughout. This replaced
buffering until 1.2 s of silence, which produced one enormous utterance and delayed every check.

## Run

```bash
cd /root/NLP_Project/app
python3 -m uvicorn server:app --host 0.0.0.0 --port 8099
```

Open `http://<host>:8099/`, pick a room code and your name, then:

- **Operator console** — `/op/<room>?name=<you>` — microphone, live transcript, checks, retract
- **Audience screen** — `/screen/<room>` — read-only projector view

Put the operator on each speaker's phone/laptop and the audience screen on the projector.

## Keyboard

| Key | Operator | Audience |
|---|---|---|
| Space | start / stop microphone | — |
| Ctrl/Cmd+C | — | — |
| `c` | clear the board | — |
| `f` | — | toggle fullscreen |

## What each piece does

| File | Role |
|---|---|
| `server.py` | FastAPI app: rooms, WebSocket fan-out, background verification |
| `pipeline.py` | claim extraction, query planning, evidence-grounded verdict, `:online` fallback |
| `research.py` | agentic loop: plan → DuckDuckGo search → rank by authority → scrape → select passages |
| `static/operator.html` | mic control, transcript, checks list, retract |
| `static/audience.html` | projector display, newest claim large |
| `static/index.html` | lobby / room setup |
| `static/app.css` | shared design system |

## Design decisions worth knowing

- **Nothing is called false without a source.** The audience card only shows REFUTED when scraped
  evidence contradicts the claim, and it links the page. This follows directly from the Phase 2
  finding that abstention (97.6% on bad evidence) is the system's safest behaviour.
- **Retrieval is the bottleneck, so it gets the engineering.** Search → rank → scrape → passage
  selection, not "ask a model if this is true".
- **Verification runs off the request path.** The room never blocks; a claim shows as *checking*
  and updates in place.
- **Trawl is one browser.** Requests are globally throttled to 2 concurrent and HTML/search
  results are cached for 10 minutes, because parallel callers otherwise just queue. Before this
  was added, a second claim took 36 s; now a two-claim utterance resolves in **5.6 s**.

## Claims are never "corrected" before checking

The extractor rewrites a spoken line into a self-contained sentence, and an early version
silently normalised the fact while doing it: **"Israel was formed in 1999" became
"Israel was formed in 1948"**, which then verified as Supported. A fact-checker that repairs
the claim first can never refute anything.

Two defences now, both tested against that exact case:

1. The prompt forbids altering any number, date, year, percentage, name or place.
2. `_introduces_numbers()` compares the digits in the rewrite against the digits in what was
   actually said. If the model invented a figure, the raw utterance is checked instead.

Result: `1999 → Refuted`, `1948 → Supported`, `40 million population → Refuted`.
Do not remove that guard without re-running those three cases.

## A story is not a list of claims

The extractor now applies one test before anything else: *"could a journalist settle this by
looking something up?"* If not, it returns a reason and nothing is verified. The rejection
categories are explicit — `personal_narrative`, `unintelligible`, `opinion`, `greeting`,
`self_description`, `question`, `procedural` — and the prompt carries worked examples,
including a first-person school anecdote that must yield **zero** claims and a
speech-recognition fragment ("not afright f right a fucked") that must yield zero.

The earlier behaviour checked story fragments against the web, which produced absurd
"Unverified" cards on the audience screen. Private experience is not a verifiable claim.

## Extraction fails open, not closed

The extractor once dropped *"the pyramids of Giza were once inhabited by Jesus"* as
"no factual claim" — a plainly checkable (and false) historical claim. Silence on a false
claim is the worst possible failure for a fact-checker, so:

- the prompt now states that a claim being false, absurd or offensive is **not** grounds for
  excluding it — extraction is not plausibility screening;
- if the model returns nothing without a specific rejection reason, `extract()` falls back to
  verifying the raw utterance (`no_reason_fallback`).

Only named rejections suppress a check. Anything the model drops without a stated reason is
verified as spoken, so a claim is never lost silently. Test after any prompt change: pyramids/Jesus, pyramids/aliens, moon/cheese
must all reach verification.

## Why a line may produce no check

The extractor is deliberately strict. It ignores greetings, opinions, predictions and
**anything about the speaker themselves** ("I am from Palestine", "my name is X") — a web
source cannot verify who is talking, and marking such a line Supported or Refuted would be
nonsense. Every transcript line therefore shows what happened:

- `checking…` — sent to the server
- `1 claim` / `2 claims` — extraction found checkable claims
- `value judgment, not a fact` / `personal attack, not a fact` / `greeting` /
  `about the speaker, not checkable` — the specific reason, not a generic message
- `check anyway` — force-check the line as a single claim

This feedback exists because silence is indistinguishable from a broken pipeline.

## Limits you should state if asked

- **Speech recognition is the browser engine** (Chrome/Edge/Safari), not Whisper. It needs
  `https` or `localhost`, and audio is processed by the browser vendor. Swapping in Groq Whisper
  is a contained change (`/api/utterance` already takes text).
- **English/Arabic UI, English-first verification.** The Arabic option transcribes in Arabic but
  the verifier prompts and most sources are English — a real Arabic path is not implemented.
- **No speaker diarisation.** Each speaker runs their own operator page, which is why attribution
  works.
- A failed verification shows **Check failed**, never "Unverified" — those mean different things
  and the audience should not mistake an outage for a judgement.

- **One model, one prompt.** `openai/gpt-4o-mini` for extraction and verdict; a stronger model
  would cost more per claim.
- **Cost** ≈ $0.002 per checked claim (extraction + verdict; scraping is free/local).

## Not deployed

Bound to `localhost:8099`. Publishing it on a public domain needs a reverse proxy and
`https` (browsers refuse microphone access on plain http), and this machine's Apache serves the
production site — not touched without approval.

## Latency budget

Measured per claim: **3–7 s** (was 16–63 s). The budget per stage:

- search: 5 s per query, 4 s for all queries together, stragglers abandoned
- page read: 3.5 s each, 2.5 s wall-clock for the batch, stop as soon as 3 pages are in
- retry: only when retrieval returned *nothing* (a second pass used to double the cost)
- verdict model call: 12 s hard timeout, 260 tokens
- pages cached by URL for 15 min; one browser scraper means checks run **one at a time**
  (`MAX_CHECKS=1`) — parallel checks queued behind each other and every one finished later

Trade-off: with fewer pages, more verdicts come back UNVERIFIED instead of REFUTED. That is the
safe direction — a slower page is not worth a confident accusation.

## Mic Check studio (game mode)

`/studio` is a second front end: four mics, timed turns, a permanent stage, audience
voting and fact points. It is served by `game.py` (in-memory rooms) through the
`/game/*` routes, and the client is `static/game.{html,js,css}` + `stage.js` + `voice.js`.

| Route | Purpose |
|---|---|
| `GET /studio` | create / join screen |
| `GET /room/<code>` | a room |
| `POST /game/create` | `{name, owner, theme}` → `{code, id, token}` |
| `POST /game/<code>/join` | `{name}` → member with token |
| `GET /game/<code>/state` | snapshot (Bearer token) |
| `POST /game/<code>/act` | `{action, value?, target?, turn?, phraseId?}` |
| `POST /game/<code>/voice` | audio clips — 503 on this server (no speech model) |

Voice recording needs a transcription model that is not shipped here; typed turns and
the browser's own speech recognition work. Rooms live in memory and expire after six
hours, so a restart clears them.

## Contributors

[Fouad (@mbakri-1)](https://github.com/mbakri-1) designed and implemented the Mic Check! game UI, including the themed lobby, animated TV and microphones, phone turn controls, and fact receipt layout.

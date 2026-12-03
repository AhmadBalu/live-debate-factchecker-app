"""Live Debate Fact Checker - server.

Roles
  operator : runs the mic for one speaker (their laptop or phone)
  audience : the projector screen, read-only, auto-updating

Flow
  browser speech recognition -> POST /api/utterance -> claim extraction
  -> web-grounded verification -> WebSocket push to operator + audience

Verification runs off the request path so the room never blocks.
"""
from __future__ import annotations

import asyncio
import difflib
import re
import os
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import pipeline
import speech

STATIC = Path(__file__).parent / "static"
app = FastAPI(title="Live Debate Fact Checker")

# room -> state
ROOMS: dict[str, dict[str, Any]] = {}
CLAIM_DEADLINE_S = 25   # a card must never spin forever; stop it and say so
MAX_CHECKS = 2          # two in flight: the browser is the bottleneck, not the CPU
MAX_ITEMS = 120         # retained history
SEEN_TTL = 900
DUP_WINDOW = 300       # fuzzy-dedupe window, seconds
DUP_RATIO = 0.85          # seconds before an identical claim may be re-checked


class Utterance(BaseModel):
    room: str
    speaker: str = ""      # attribution is optional
    text: str
    context: str = ""      # speech just before this segment, to resolve "they/this"


class Presence(BaseModel):
    room: str
    speaker: str
    speaking: bool


class Floor(BaseModel):
    room: str
    speaker: str


class ForcedCheck(BaseModel):
    room: str
    speaker: str = ""      # attribution is optional
    text: str


class Control(BaseModel):
    room: str
    id: str | None = None


def room(rid: str) -> dict[str, Any]:
    st = ROOMS.get(rid)
    if st is None:
        st = {
            "sockets": set(),
            "items": deque(maxlen=MAX_ITEMS),
            "seen": {},
            "sem": asyncio.Semaphore(MAX_CHECKS),
            "started": time.time(),
            "paused": False,
            "speakers": {},          # name -> {speaking, last, color}
            "floor": None,           # who is currently being attributed
            "claim_owner": {},       # claim hash -> speaker, for cross-mic dedupe
        }
        ROOMS[rid] = st
    return st


async def broadcast(rid: str, payload: dict) -> None:
    dead = []
    for ws in list(room(rid)["sockets"]):
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        room(rid)["sockets"].discard(ws)


PALETTE = ["#38bdf8", "#f472b6", "#a78bfa", "#fbbf24", "#34d399", "#fb923c"]


def _norm_claim(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).strip()


_NUM = re.compile(r"\d[\d,\.]*")


def _nums(s: str) -> set:
    return {n.replace(",", "").strip(".") for n in _NUM.findall(s or "")}


def _words(s: str) -> set:
    return {w for w in _norm_claim(s).split() if len(w) > 3}


def _near_dup(st, claim: str, now: float) -> bool:
    """Overlapping audio windows re-extract the same sentence with slightly
    different wording ("enrollment fell by 4 percent" vs "the Department of
    Education says enrollment fell by 4 percent"). Exact hashing misses those."""
    n = _norm_claim(claim)
    if len(n) < 12:
        return False
    for it in list(st["items"])[:40]:
        if now - it.get("ts", 0) > DUP_WINDOW:
            continue
        o = _norm_claim(it.get("claim", ""))
        if not o:
            continue
        if n in o or o in n:
            return True
        if difflib.SequenceMatcher(None, n, o).ratio() >= DUP_RATIO:
            return True
        # same distinctive figure + overlapping subject = the same assertion, even
        # when the wording differs ("93% reject 9/11" vs "93 percent of Muslims...")
        shared_nums = {x for x in (_nums(claim) & _nums(it.get("claim", ""))) if len(x) >= 2}
        if shared_nums:
            a, b = _words(claim), _words(it.get("claim", ""))
            # one substantial shared word plus the same figure is the same fact;
            # jaccard alone misses "Gallup polled 35,000" vs "93% ... Gallup poll of 35,000"
            if any(len(w) >= 5 for w in (a & b)):
                return True
    return False


MERGE_WINDOW = 90       # seconds in which a detail can join an existing claim
MERGE_MAX_LEN = 420


def _extension_target(st, claim: str, speaker: str, now: float):
    """Find a card this claim is a *detail* of, so both end up in one check.

    "93% of Muslims reject 9/11" followed by "Gallup surveyed 35,000 of them" is one
    assertion with its sample size, not two facts. Two substantial shared words is the
    signal; the merged text is re-verified once as a whole.
    """
    a = _words(claim)
    if not a:
        return None
    for it in list(st["items"])[:12]:
        if now - it.get("ts", 0) > MERGE_WINDOW:
            continue
        if it.get("merged") or (it.get("speaker") or "") != (speaker or ""):
            continue
        b = _words(it.get("claim", ""))
        shared = {w for w in (a & b) if len(w) >= 5}
        # three shared words: "islam"+"religion" alone fuses two unrelated assertions
        if len(shared) >= 3 and len(it.get("claim", "")) + len(claim) <= MERGE_MAX_LEN:
            return it
    return None


def _register_speaker(st: dict, name: str) -> dict:
    name = (name or "Speaker").strip()[:40] or "Speaker"
    sp = st["speakers"].get(name)
    if sp is None:
        sp = {"name": name, "speaking": False, "color": PALETTE[len(st["speakers"]) % len(PALETTE)],
              "claims": 0}
        st["speakers"][name] = sp
    return sp


def public_state(rid: str) -> dict:
    st = room(rid)
    return {
        "room": rid,
        "paused": st["paused"],
        "speakers": sorted(st["speakers"].values(), key=lambda s: s["name"]),
        "floor": st["floor"],
        "cross_talk": len(st["speakers"]) > 1,
        "items": list(st["items"]),
        "stats": {
            "checked": sum(1 for i in st["items"] if i.get("verdict")),
            "refuted": sum(1 for i in st["items"] if i.get("verdict") == "REFUTED"),
        },
    }


# ---------------------------------------------------------------- pages
@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/op/{rid}")
async def operator(rid: str):
    return FileResponse(STATIC / "operator.html")


@app.get("/join/{rid}")
async def join(rid: str):
    return FileResponse(STATIC / "join.html")


@app.get("/screen/{rid}")
async def screen(rid: str):
    return FileResponse(STATIC / "audience.html")


@app.get("/api/state/{rid}")
async def state(rid: str):
    return JSONResponse(public_state(rid))


# ---------------------------------------------------------------- websocket
@app.websocket("/ws/{rid}")
async def ws_endpoint(ws: WebSocket, rid: str):
    await ws.accept()
    st = room(rid)
    st["sockets"].add(ws)
    await ws.send_json({"type": "state", **public_state(rid)})
    try:
        while True:
            # keepalive / client commands
            msg = await ws.receive_json()
            if msg.get("type") == "clear":
                await do_clear(rid)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        st["sockets"].discard(ws)


# ---------------------------------------------------------------- pipeline
async def investigate(rid: str, speaker: str, claim: str, det_id: str,
                      context: str = "") -> None:
    """Verify one claim and stream the result."""
    st = room(rid)
    async with st["sem"]:
        try:
            fut = asyncio.get_running_loop().run_in_executor(
                None, lambda: pipeline.verify_claim(claim, context=context)
            )
            res = await asyncio.wait_for(fut, timeout=CLAIM_DEADLINE_S)
        except asyncio.TimeoutError:
            res = {
                "verdict": None,
                "failed": True,
                "confidence": 0.0,
                "explanation": "This check did not finish in time.",
                "source_url": "", "source_title": "", "evidence": [],
                "evidence_state": "none", "domains": [],
                "latency_s": CLAIM_DEADLINE_S, "cost_usd": 0,
                "error": "timeout",
            }
        except Exception as e:  # noqa: BLE001
            res = {
                "verdict": None,
                "failed": True,
                "confidence": 0.0,
                "explanation": "Could not reach the verification service.",
                "source_url": "",
                "source_title": "",
                "latency_s": 0,
                "cost_usd": 0,
                "error": str(e)[:200],
            }

    for item in st["items"]:
        if item["id"] == det_id:
            if (item.get("claim") or "") != claim:
                # the card was extended while this check ran; its verdict is stale
                return
            # the checker may have decontextualised the claim while researching;
            # show the rewritten sentence rather than the raw transcript
            new_text = (res.get("claim") or "").strip()
            if new_text and len(new_text) > 12 and new_text != item.get("claim"):
                item["claim"] = new_text
            item.update(res)
            item["status"] = "done"
            break
    await broadcast(rid, {"type": "verdict", "id": det_id, "result": res})


@app.post("/api/floor")
async def set_floor(f: Floor):
    """Who gets credit for what the shared mic hears next.

    One microphone cannot separate two overlapping voices, so attribution follows
    the floor: the console switches it as the debate moves between speakers.
    """
    rid = f.room.strip()[:64] or "debate"
    st = room(rid)
    sp = _register_speaker(st, f.speaker)
    st["floor"] = sp["name"]
    # only one speaker holds the floor at a time
    for other in st["speakers"].values():
        if other["name"] != sp["name"]:
            other["speaking"] = False
    sp["speaking"] = True
    await broadcast(rid, {"type": "presence", "speakers": sorted(
        st["speakers"].values(), key=lambda s: s["name"]), "floor": st["floor"],
        "cross_talk": len(st["speakers"]) > 1})
    return {"ok": True, "floor": st["floor"]}


@app.post("/api/presence")
async def presence(p: Presence):
    """Used for cross-talk: who currently has the floor."""
    rid = p.room.strip()[:64] or "debate"
    st = room(rid)
    sp = _register_speaker(st, p.speaker)
    sp["speaking"] = bool(p.speaking)
    sp["last"] = time.time()
    await broadcast(rid, {"type": "presence", "speakers": sorted(
        st["speakers"].values(), key=lambda s: s["name"]),
        "cross_talk": len(st["speakers"]) > 1})
    return {"ok": True, "speakers": len(st["speakers"])}


def _split_utterances(text: str, max_chars: int = 240) -> list[str]:
    """Break a transcript into the pieces a live mic would have produced.

    A recorded clip arrives as one wall of text; the checker works on utterances, so
    every sentence becomes its own segment (a live room gets one final result per
    silence, which is roughly per sentence). Stray fragments are folded forward.
    """
    parts = re.split(r"(?<=[.!?])\s+", (text or "").strip())
    out: list[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if out and len(out[-1]) < 25:
            out[-1] = (out[-1] + " " + p).strip()
            continue
        while len(p) > max_chars:
            cut = p.rfind(" ", 0, max_chars)
            cut = cut if cut > 40 else max_chars
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if p:
            out.append(p)
    return [o for o in out if len(o) >= 12]


# Upload jobs live in memory: this is a test hook, not a feature with a database.
_AUDIO_JOBS: dict[str, dict] = {}
_AUDIO_DIR = Path("/tmp/fc_audio")
_AUDIO_DIR.mkdir(exist_ok=True)


def _probe_duration(path: str) -> float:
    """Exact clip length, so the player can be scrubbed even when the browser refuses
    to read metadata for the format (mp3 in headless Chromium, for one)."""
    import subprocess
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=60).stdout.strip()
        return float(out)
    except Exception:  # noqa: BLE001
        return 0.0


def _split_audio(path: str, outdir: str) -> list[str]:
    """Cut a long recording into 60 s pieces ffmpeg can hand to the transcriber."""
    import subprocess
    subprocess.run(
        ["ffmpeg", "-v", "error", "-i", path, "-f", "segment", "-segment_time", "60",
         "-c:a", "libmp3lame", "-b:a", "64k", "-y", os.path.join(outdir, "c%03d.mp3")],
        check=True, timeout=900)
    return sorted(str(p) for p in Path(outdir).glob("c*.mp3"))


async def _run_audio_job(job_id: str, rid: str, path: str) -> None:
    """Transcribe a whole recording chunk by chunk, feeding the room as it goes.

    A debate recording is an hour long; sending it in one request would stall the
    browser and hit Cloudflare's timeout. Each 60 s piece is transcribed, shown in
    the live transcript, and checked exactly as live speech would be.
    """
    job = _AUDIO_JOBS[job_id]
    loop = asyncio.get_running_loop()
    outdir = str(_AUDIO_DIR / job_id)
    Path(outdir).mkdir(parents=True, exist_ok=True)
    try:
        job["status"] = "splitting"
        job["duration"] = await loop.run_in_executor(None, _probe_duration, path)
        chunks = await loop.run_in_executor(None, _split_audio, path, outdir)
        job["total"] = len(chunks)
        job["status"] = "transcribing"
        # transcribe several chunks at once -- a 90-minute debate is 90 chunks and each
        # call takes ~15 s, but the results are still fed to the room in file order
        sem = asyncio.Semaphore(4)

        async def _tx(chunk: str) -> str:
            async with sem:
                try:
                    out = await loop.run_in_executor(
                        None, lambda: speech.transcribe(open(chunk, "rb").read()))
                except Exception as e:  # noqa: BLE001
                    job["errors"].append(str(e)[:120])
                    out = ""
                job["done"] += 1
                return out

        tasks = [asyncio.create_task(_tx(c)) for c in chunks]
        context = ""
        for i, task in enumerate(tasks, 1):
            txt = (await task or "").strip()
            if txt:
                txt = txt.strip()
                job["transcript"] = (job["transcript"] + " " + txt).strip()
                for piece in _split_utterances(txt):
                    try:
                        res = await utterance(Utterance(room=rid, speaker="", text=piece,
                                                        context=context))
                        if isinstance(res, dict):
                            job["claims"] += int(res.get("claims") or 0)
                    except Exception:  # noqa: BLE001
                        pass
                    context = (context + " " + piece)[-600:]
                job["segments"].append({"t": (i - 1) * 60, "text": txt})
                await broadcast(rid, {"type": "raw", "text": txt})
        job["status"] = "done"
    except Exception as e:  # noqa: BLE001
        job["status"] = "error"
        job["error"] = str(e)[:200]
    finally:
        job["finished"] = True
        for f in Path(outdir).glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            os.rmdir(outdir)
            os.unlink(path)
        except OSError:
            pass


@app.post("/api/audio/{rid}")
async def audio_upload(rid: str, file: UploadFile = File(...)):
    """Temporary testing hook: run a recording through the same checks as live speech."""
    room_id = (rid or "debate").strip()[:64]
    raw = await file.read()
    if len(raw) < 2_000:
        return JSONResponse({"ok": False, "error": "file is empty or too short"}, status_code=400)
    if len(raw) > 300 * 1024 * 1024:
        return JSONResponse({"ok": False, "error": "file is over 300 MB"}, status_code=413)

    job_id = uuid.uuid4().hex[:10]
    path = str(_AUDIO_DIR / f"{job_id}{Path(file.filename or 'a.mp3').suffix or '.mp3'}")
    with open(path, "wb") as fh:
        fh.write(raw)

    _AUDIO_JOBS[job_id] = {"status": "queued", "done": 0, "total": 0, "transcript": "",
                           "claims": 0, "errors": [], "error": "", "finished": False, "segments": [], "duration": 0.0,
                           "room": room_id, "name": file.filename or "clip"}
    asyncio.create_task(_run_audio_job(job_id, room_id, path))
    return {"ok": True, "job": job_id}


@app.get("/api/audio/job/{job_id}")
async def audio_job(job_id: str):
    job = _AUDIO_JOBS.get(job_id)
    if not job:
        return JSONResponse({"ok": False, "error": "unknown job"}, status_code=404)
    return {"ok": True, **{k: job[k] for k in
                           ("status", "done", "total", "transcript", "claims", "error",
                            "finished", "name")},
            "errors": job["errors"][:3], "segments": job["segments"],
            "duration": job.get("duration") or 0.0}


@app.post("/api/utterance")
async def utterance(u: Utterance):
    rid = u.room.strip()[:64] or "debate"
    st = room(rid)
    text = (u.text or "").strip()
    if st["paused"]:
        return {"claims": 0, "paused": True, "scanned": 0}
    if len(text) < 12:
        return {"claims": 0, "scanned": len(text), "reason": "too_short"}

    try:
        found, reason = await asyncio.get_running_loop().run_in_executor(
            None, lambda: pipeline.extract(text, u.context or "")
        )
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"claims": 0, "error": str(e)[:200]}, status_code=502)

    now = time.time()
    launched = 0
    # attribution is optional: a plain debate just wants the claims checked
    who = (u.speaker or "").strip()
    sp = _register_speaker(st, who) if who else None
    for c in found:
        # a detail of a card already on screen joins that card instead of becoming
        # a second check for the same assertion
        ext = _extension_target(st, c["claim"], who, now)
        if ext is not None:
            ext["claim"] = (ext["claim"].rstrip(". ") + ". " + c["claim"]).strip()[:MERGE_MAX_LEN]
            ext["status"] = "checking"
            ext["verdict"] = None
            ext["merged"] = True
            await broadcast(rid, {"type": "claim", "item": ext})
            asyncio.create_task(investigate(rid, ext["speaker"], ext["claim"],
                                            ext["id"], u.context or ""))
            launched += 1
            continue

        cid = pipeline.claim_id(rid, c["claim"])
        last = st["seen"].get(cid)
        if (last and now - last < SEEN_TTL) or _near_dup(st, c["claim"], now):
            # In cross-talk the same sentence can be picked up by the other mic.
            # The first speaker to produce it keeps credit; the second is dropped.
            continue
        st["seen"][cid] = now
        if sp:
            st["claim_owner"][cid] = sp["name"]

        det_id = uuid.uuid4().hex[:10]
        item = {
            "id": det_id,
            "speaker": who,
            "color": (sp["color"] if sp else None),
            "claim": c["claim"],
            "claim_type": c.get("type", "event"),
            "verdict": None,
            "status": "checking",
            "ts": now,
        }
        st["items"].appendleft(item)
        if sp:
            sp["claims"] += 1
        await broadcast(rid, {"type": "claim", "item": item})
        asyncio.create_task(investigate(rid, item["speaker"], item["claim"], det_id,
                                        u.context or ""))
        launched += 1

    return {"claims": launched, "scanned": len(text),
            "reason": None if launched else reason}


@app.post("/api/check")
async def check_forced(f: ForcedCheck):
    """Verify arbitrary text as a single claim, bypassing claim extraction.

    The extractor deliberately ignores greetings, opinions and self-description,
    but the operator may know something is checkable. This is that override.
    """
    rid = f.room.strip()[:64] or "debate"
    st = room(rid)
    text = (f.text or "").strip()
    if len(text) < 8:
        return {"claims": 0, "forced": True}
    det_id = uuid.uuid4().hex[:10]
    item = {
        "id": det_id,
        "speaker": (f.speaker or "").strip()[:40],
        "claim": text[:400],
        "claim_type": "forced",
        "verdict": None,
        "status": "checking",
        "ts": time.time(),
    }
    st["items"].appendleft(item)
    await broadcast(rid, {"type": "claim", "item": item})
    asyncio.create_task(investigate(rid, item["speaker"], item["claim"], det_id))
    return {"claims": 1, "forced": True, "id": det_id}


@app.post("/api/clear")
async def clear(c: Control):
    await do_clear(c.room)
    return {"ok": True}


async def do_clear(rid: str) -> None:
    st = room(rid)
    st["items"].clear()
    st["seen"].clear()
    await broadcast(rid, {"type": "clear"})


@app.post("/api/pause")
async def pause(c: Control):
    st = room(c.room)
    st["paused"] = not st["paused"]
    await broadcast(c.room, {"type": "paused", "paused": st["paused"]})
    return {"paused": st["paused"]}


@app.post("/api/retract")
async def retract(c: Control):
    """Operator removes a wrong card - the audience screen must not accuse falsely."""
    st = room(c.room)
    st["items"] = deque((i for i in st["items"] if i["id"] != c.id), maxlen=MAX_ITEMS)
    await broadcast(c.room, {"type": "retract", "id": c.id})
    return {"ok": True}


@app.get("/healthz")
async def healthz():
    return {"ok": True, "rooms": len(ROOMS)}


# =====================================================================
# Mic Check — the studio game (static/game.*). The client renders
# snapshots; game.py owns every seat, turn, vote and point.
# =====================================================================
import game as game_mod                                              # noqa: E402
from fastapi import Header                                          # noqa: E402
from fastapi.responses import RedirectResponse                      # noqa: E402


class GameCreate(BaseModel):
    name: str = "Debate room"
    owner: str = "Host"
    theme: str = "studio"


class GameJoin(BaseModel):
    name: str = "Guest"


class GameAct(BaseModel):
    action: str
    value: Any = None
    target: Any = None
    turn: Any = None
    phraseId: Any = None


def _member(authorization: str, code: str):
    """Resolve the bearer token to a player. Every game route needs a seat."""
    room_ = game_mod.REGISTRY.get(code)
    token = (authorization or "").removeprefix("Bearer ").strip()
    return room_, room_.by_token(token)


async def _verify_receipt(room_: "game_mod.Room", receipt: dict, text: str,
                          player: "game_mod.Player", context: str = "") -> None:
    """One receipt, three chances.

    A single transport hiccup used to freeze the card at "Check failed", which
    reads to the room as a broken product. The check is cheap and idempotent, so
    retry with backoff before admitting defeat.
    """
    loop = asyncio.get_running_loop()
    res = None
    last_err = ""
    for attempt in range(3):
        try:
            candidate = await loop.run_in_executor(
                None, lambda: pipeline.verify_claim(text, context=context))
            if candidate and not candidate.get("failed"):
                res = candidate
                break
            last_err = (candidate or {}).get("explanation") or "empty result"
        except Exception as e:  # noqa: BLE001
            last_err = str(e)[:160]
        if attempt < 2:
            receipt["explanation"] = "Retrying the check…"
            await asyncio.sleep(0.7 * (attempt + 1))

    if res is None:
        receipt.update(status="failed",
                       explanation="The checker could not be reached on this one "
                                   f"({last_err[:90]}). The claim is still on the board — "
                                   "run it again if it matters.")
        return

    evidence = [e for e in (res.get("evidence") or []) if e.get("url")][:3]
    verdict = res.get("verdict")
    receipt["explanation"] = res.get("explanation") or ""
    receipt["sources"] = [{"url": e["url"], "title": e.get("title") or ""} for e in evidence]
    if not evidence:
        receipt["status"] = "done"
        receipt["verdict"] = "NO_SOURCES"
    else:
        receipt["status"] = "done"
        receipt["verdict"] = verdict or "UNVERIFIED"
    if receipt.get("verdict") == "SUPPORTED":
        player.points += 1


@app.get("/studio")
async def studio():
    return FileResponse(STATIC / "game.html")


@app.get("/room/{code}")
async def game_room(code: str):
    return FileResponse(STATIC / "game.html")


@app.get("/game/config")
async def game_config():
    return {
        "publicBaseUrl": "",          # blank: the client falls back to its origin
        "wifiBaseUrl": "",
        "httpsTestUrl": "",
        "localVoice": True,           # clips are transcribed server-side (speech.py)
        "verificationReady": True,
        "guestGateway": False,
    }


@app.get("/game/qr")
async def game_qr(url: str = ""):
    """QR codes are drawn by a public service; nothing here needs a QR encoder."""
    if not url.startswith(("http://", "https://")):
        return JSONResponse({"detail": "url must be absolute"}, status_code=400)
    from urllib.parse import quote
    return RedirectResponse(
        f"https://api.qrserver.com/v1/create-qr-code/?size=220x220&margin=8&data={quote(url, safe='')}",
        status_code=307)


@app.post("/game/create")
async def game_create(c: GameCreate):
    room_ = game_mod.REGISTRY.create(c.name, c.owner, c.theme)
    me = room_.player(room_.owner)
    return me.member(room_.code)


@app.post("/game/{code}/join")
async def game_join(code: str, j: GameJoin):
    room_ = game_mod.REGISTRY.get(code)
    name = (j.name or "").strip()[:32] or "Guest"
    p = game_mod.Player(name)
    room_.players[p.id] = p
    return p.member(room_.code)


@app.get("/game/{code}/state")
async def game_state(code: str, authorization: str = Header("")):
    room_, me = _member(authorization, code)
    me.last_seen = time.time()
    return room_.state(me)


@app.post("/game/{code}/act")
async def game_act(code: str, a: GameAct, authorization: str = Header("")):
    async with game_mod.REGISTRY.lock:
        room_, me = _member(authorization, code)
        me.last_seen = time.time()
        body = {"value": a.value, "target": a.target, "turn": a.turn,
                "phraseId": a.phraseId}
        try:
            state = game_mod.apply_action(
                room_, me, a.action, body,
                lambda receipt, text, player, ctx="": asyncio.create_task(
                    _verify_receipt(room_, receipt, text, player, ctx)))
        except game_mod.GameError as e:
            return JSONResponse({"detail": e.message}, status_code=e.status)
        return state


@app.post("/game/{code}/voice")
async def game_voice(code: str, request: Request,
                     turn: str = "", clip: str = "",
                     authorization: str = Header("")):
    """A recorded phrase: transcribe it, then treat it as a typed phrase.

    Phones (above all iPhones) have no Web Speech API, but they do have
    MediaRecorder — so the microphone works on stage by sending audio here.
    """
    room_, me = _member(authorization, code)
    raw = await request.body()
    if not raw:
        return JSONResponse({"detail": "No audio was sent."}, status_code=400)
    try:
        text = await asyncio.get_running_loop().run_in_executor(
            None, speech.transcribe, raw)
    except speech.SpeechError as e:
        return JSONResponse({"detail": str(e)}, status_code=422)

    phrase_id = (clip or uuid.uuid4().hex)[:64]
    if not turn:                      # mic test in the lobby
        return {"text": text}

    async with game_mod.REGISTRY.lock:
        try:
            state = game_mod.apply_action(
                room_, me, "phrase",
                {"value": text, "turn": turn, "phraseId": phrase_id},
                lambda receipt, txt, player, ctx="": asyncio.create_task(
                    _verify_receipt(room_, receipt, txt, player, ctx)))
        except game_mod.GameError as e:
            return JSONResponse({"detail": e.message, "text": text}, status_code=e.status)
    return {"text": text, "phraseId": phrase_id, "state": state}


app.mount("/static", StaticFiles(directory=STATIC), name="static")

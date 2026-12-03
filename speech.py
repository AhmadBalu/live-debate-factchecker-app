"""Speech-to-text for recorded turns.

Phones without the Web Speech API (every iPhone) can still play: the browser
records a clip with MediaRecorder, this module turns it into text. That is the
difference between "type your turn" and a working microphone on stage.

The audio model is reached through the same OpenRouter key the verifier uses;
no local Whisper weights are shipped with the repo.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import urllib.request

ASR_MODEL = os.environ.get("ASR_MODEL", "xiaomi/mimo-v2.6-flash-mopd")
MAX_BYTES = 20 * 1024 * 1024
TIMEOUT_S = 45


class SpeechError(Exception):
    pass


def _key() -> str:
    k = os.environ.get("OPENROUTER_API_KEY")
    if k:
        return k
    for line in open("/root/.hermes/.env", encoding="utf-8"):
        if line.startswith("OPENROUTER_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SpeechError("OPENROUTER_API_KEY is not configured")


def to_wav(raw: bytes) -> bytes:
    """Whatever MediaRecorder produced (webm/opus, mp4/aac, ogg) -> 16 kHz mono wav.

    The audio model accepts wav; browsers do not record wav.
    """
    if len(raw) > MAX_BYTES:
        raise SpeechError("That clip is too large — keep it under 20 MB.")
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "in.bin")
        dst = os.path.join(d, "out.wav")
        with open(src, "wb") as f:
            f.write(raw)
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", src,
                 "-ac", "1", "-ar", "16000", "-f", "wav", dst],
                check=True, timeout=30, capture_output=True)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            raise SpeechError("That audio could not be read — try recording again.") from e
        with open(dst, "rb") as f:
            return f.read()


def transcribe(raw: bytes) -> str:
    wav = to_wav(raw)
    if len(wav) < 2000:
        raise SpeechError("That clip was too short to hear anything.")
    key = _key()
    body = {
        "model": ASR_MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text":
                 "Transcribe this audio exactly as spoken, in its original language. "
                 "Return only the transcript, with no commentary, no quotation marks and "
                 "no speaker labels. If there is no speech, return an empty string."},
                {"type": "input_audio",
                 "input_audio": {"data": base64.b64encode(wav).decode(), "format": "wav"}},
            ],
        }],
        "max_tokens": 400,
        "temperature": 0,
    }
    req = urllib.request.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            d = json.load(r)
    except Exception as e:  # noqa: BLE001
        raise SpeechError(f"Transcription failed: {str(e)[:120]}") from e
    try:
        text = (d["choices"][0]["message"]["content"] or "").strip()
    except (KeyError, IndexError, TypeError) as e:
        raise SpeechError("Transcription returned nothing usable.") from e
    text = text.strip().strip('"').strip("“”").strip()
    if not text:
        raise SpeechError("No speech was detected in that clip.")
    return text[:1200]

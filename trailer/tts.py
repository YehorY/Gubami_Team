"""Text -> wav for the trailer's narration (task 66), reusable for "read the briefing aloud".

    python trailer/tts.py "Night shift at the expense desk." out.wav [--voice 2rvLkgYrTjtRKncj] [--speed 0.92]

Provider: Gradium when GRADIUM_API_KEY is set (environment, else the repo's .env); otherwise Gemini TTS
(GEMINI_API_KEY) as the fallback. Keys are read into the process and never printed. When the task-67 module
`auditclue.voice` is importable its cached `Voice.speak` is used (same REST call, cache by text+voice+speed);
otherwise the same request is made here: POST https://api.gradium.ai/api/speech/tts with
{text, voice_id, output_format: "wav", only_audio: true, json_config: {"padding_bonus": ...}} -> wav bytes.
Pauses: write ` <break time="0.6s" /> ` (0.1-2.0 s, spaces around it) inside the text.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import wave
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
GRADIUM_URL = (os.environ.get("GRADIUM_API_BASE") or "https://api.gradium.ai/api") + "/speech/tts"
WARREN = "2rvLkgYrTjtRKncj"  # Gradium catalogue voice "Warren": low, chest-deep, US
GEMINI_MODEL = "gemini-3.8-flash-tts"
GEMINI_VOICE = "Algenib"


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        try:
            from dotenv import dotenv_values

            value = dotenv_values(REPO / ".env").get(name) or ""
        except Exception:  # noqa: BLE001 - no dotenv, no .env
            value = ""
    return value.strip()


def provider() -> str:
    return "gradium" if _env("GRADIUM_API_KEY") else ("gemini" if _env("GEMINI_API_KEY") else "none")


NARRATOR = "W5bzkfJRfZDEfrYI"  # "Audit Clue Narrator", designed with Gradium Voice Design (trailer/NARRATOR_VOICE.txt)
NARRATOR_CONFIG = {"padding_bonus": 1.0, "temp": 0.6}  # the settings of the audition the team lead approved


def _gradium(text: str, voice: str, speed: float, cache: Path, json_config: dict | None = None) -> bytes:
    if json_config is None and voice == NARRATOR:
        json_config = NARRATOR_CONFIG
    if json_config is not None:  # exact settings: a direct call (the task-67 cache only knows a speed), cached here
        import hashlib

        key = hashlib.sha256(json.dumps([text, voice, json_config], sort_keys=True).encode()).hexdigest()
        hit = cache / f"{key}.wav"
        if hit.exists():
            return hit.read_bytes()
        import httpx

        body = {"text": text, "voice_id": voice, "output_format": "wav", "only_audio": True, "model_name": "default",
                "json_config": json.dumps(json_config)}
        r = httpx.post(GRADIUM_URL, json=body, timeout=90,
                       headers={"x-api-key": _env("GRADIUM_API_KEY"), "content-type": "application/json"})
        if r.status_code != 200 or r.headers.get("content-type", "").startswith(("application/json", "text/")):
            raise RuntimeError(f"Gradium answered {r.status_code}")
        cache.mkdir(parents=True, exist_ok=True)
        hit.write_bytes(r.content)
        return r.content
    try:
        sys.path.insert(0, str(REPO))
        from auditclue.voice import Voice  # task 67: cached, capped, logged

        data, _ = Voice(cache, key=_env("GRADIUM_API_KEY"), max_calls=400).speak(text, voice=voice, speed=speed,
                                                                                kind="trailer")
        return data
    except ImportError:
        pass
    import httpx

    body = {"text": text, "voice_id": voice, "output_format": "wav", "only_audio": True}
    padding = round(-(speed - 1.0) * 4, 2)
    if padding:
        body["json_config"] = json.dumps({"padding_bonus": padding})
    r = httpx.post(GRADIUM_URL, json=body, timeout=60,
                   headers={"x-api-key": _env("GRADIUM_API_KEY"), "content-type": "application/json"})
    if r.status_code != 200 or r.headers.get("content-type", "").startswith(("application/json", "text/")):
        raise RuntimeError(f"Gradium answered {r.status_code}")
    return r.content


def _gemini(text: str, style: str = "Say in a low, dry, deadpan, unhurried voice, like a tired detective speaking quietly "
                                   "across a desk at midnight:", voice: str | None = None) -> bytes:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=_env("GEMINI_API_KEY"), http_options={"api_version": "v1beta"})
    resp = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=f"{style}\n\n{text.replace('<break time=', '').replace(' />', '')}",
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice or GEMINI_VOICE))),
        ),
    )
    pcm = resp.candidates[0].content.parts[0].inline_data.data  # 24 kHz, 16-bit, mono PCM
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(pcm)
    return buf.getvalue()


def speak(text: str, out: Path, *, voice: str = WARREN, speed: float = 1.0,
          cache: Path = REPO / "trailer" / "out" / "tts-cache", force: str | None = None) -> str:
    """Write `text` as wav to `out`; returns the provider used. `force`: "gradium" or "gemini" (voice = its name)."""
    which = force or provider()
    if which == "gradium":
        data = _gradium(text, voice, speed, cache)
    elif which == "gemini":
        data = _gemini(text, voice=None if voice == WARREN else voice)
    else:
        raise RuntimeError("no voice provider: set GRADIUM_API_KEY (or GEMINI_API_KEY)")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return which


BREAK_RE = __import__("re").compile(r'\s*<break time="([\d.]+)s"\s*/>\s*')


def sentences(text: str, gap: float = 0.35) -> list[tuple[str, float]]:
    """Split a line into (sentence, silence after it): at <break> tags (their time) and at sentence ends (`gap`)."""
    import re

    out: list[tuple[str, float]] = []
    parts = BREAK_RE.split(text)  # text, time, text, time, ...
    for i in range(0, len(parts), 2):
        chunk = parts[i].strip()
        pause = float(parts[i + 1]) if i + 1 < len(parts) else 0.0
        pieces = [p for p in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", chunk) if p.strip()]
        for j, piece in enumerate(pieces):
            out.append((piece.strip(), pause if j == len(pieces) - 1 else gap))
    if out:
        out[-1] = (out[-1][0], 0.0)
    return out


def speak_by_sentence(text: str, out: Path, *, voice: str, json_config: dict | None = None, speed: float = 1.0,
                      gap: float = 0.35, force: str | None = None,
                      cache: Path = REPO / "trailer" / "out" / "tts-cache") -> str:
    """One request per sentence (no <break> inside a request); the pauses become silence between the sentence wavs."""
    import numpy as np

    which = force or provider()
    rate, chunks = None, []
    for sentence, pause in sentences(text, gap):
        if which == "gradium":
            data = _gradium(sentence, voice, speed, cache, json_config=json_config)
        else:
            data = _gemini(sentence, voice=voice)
        with wave.open(io.BytesIO(data)) as w:
            r, ch = w.getframerate(), w.getnchannels()
            x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        if ch == 2:
            x = x[::2]
        if rate is None:
            rate = r
        elif r != rate:  # resample by index if a provider changes rate (not expected)
            x = np.interp(np.linspace(0, len(x), int(len(x) * rate / r), endpoint=False), np.arange(len(x)), x).astype(np.int16)
        # trim edge silence of each sentence; drop anything after a silence of 0.7 s or more (a stray artefact
        # after the sentence was seen with candidate voices), then add the pause
        loud = np.nonzero(np.abs(x) > 400)[0]
        if len(loud):
            x = x[max(0, loud[0] - int(0.03 * rate)):]
            win = int(0.02 * rate)
            env = np.array([np.abs(x[i:i + win]).mean() for i in range(0, len(x), win)])
            voiced = env > 60
            end, quiet = len(env), 0
            for i, v in enumerate(voiced):
                quiet = 0 if v else quiet + 1
                if quiet * 0.02 >= 0.7 and voiced[: i + 1].any():
                    end = i - quiet + 1
                    break
            x = x[: end * win]
            loud = np.nonzero(np.abs(x) > 400)[0]
            x = x[: (loud[-1] + int(0.08 * rate)) if len(loud) else len(x)]
        chunks += [x, np.zeros(int((max(pause, gap) if pause else 0.0) * rate), dtype=np.int16)]
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate or 48000)
        w.writeframes(np.concatenate(chunks).tobytes())
    return which


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("text")
    ap.add_argument("out", type=Path)
    ap.add_argument("--voice", default=WARREN)
    ap.add_argument("--speed", type=float, default=1.0)
    a = ap.parse_args()
    print(speak(a.text, a.out, voice=a.voice, speed=a.speed), a.out)

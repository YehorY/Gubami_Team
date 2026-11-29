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


def _gradium(text: str, voice: str, speed: float, cache: Path) -> bytes:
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


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("text")
    ap.add_argument("out", type=Path)
    ap.add_argument("--voice", default=WARREN)
    ap.add_argument("--speed", type=float, default=1.0)
    a = ap.parse_args()
    print(speak(a.text, a.out, voice=a.voice, speed=a.speed), a.out)

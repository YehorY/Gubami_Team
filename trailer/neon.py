"""Task 66: ask Gemini Neon (art director / script editor) with text and images; prints the answer.
    python trailer/neon.py <prompt file> [image ...] > answer.md       (GEMINI_API_KEY from env or .env, never printed)"""
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from google import genai
from google.genai import types

key = os.environ.get("GEMINI_API_KEY") or dotenv_values(Path(__file__).resolve().parent.parent / ".env").get("GEMINI_API_KEY")
client = genai.Client(api_key=key, http_options={"api_version": "v1beta"})
parts = [types.Part.from_text(text=Path(sys.argv[1]).read_text())]
for p in sys.argv[2:]:
    mime = "image/png" if p.endswith(".png") else "image/jpeg" if p.endswith((".jpg", ".jpeg")) else "text/plain"
    if mime == "text/plain":
        parts.append(types.Part.from_text(text=f"--- {Path(p).name} ---\n" + Path(p).read_text()))
    else:
        parts.append(types.Part.from_bytes(data=Path(p).read_bytes(), mime_type=mime))
r = client.models.generate_content(model=os.environ.get("NEON_MODEL", "gemini-4-neon"), contents=parts)
print(r.text)

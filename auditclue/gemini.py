"""Gemini reads correspondence for meaning: admission, pressure, instructions to bypass a control.

It returns labels with exact quotes; it never decides responsibility. Every answer is checked in code:
a quote must appear in the message it cites, the label must be one of LABELS, the row must exist.
Anything that fails is dropped. Answers are cached on disk by a hash of (model, prompt, messages), so a
rerun costs nothing and gives the same result. With no API key the reader is skipped, not faked.
"""

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

LABELS = ("admission", "pressure", "bypass_instruction", "personal_benefit", "concealment", "routine")
PROMPT = """You are helping an auditor read internal company correspondence about one ledger entry.
For each message, decide whether it shows any of:
- admission: the writer says they did, signed, approved or arranged something themselves
- pressure: someone urges speed or asks to skip normal checks
- bypass_instruction: an instruction to go around a control (approval, three-way match, payment run, bank-detail check)
- personal_benefit: the writer or someone close to them benefits personally
- concealment: hiding, deleting, back-dating or asking not to record something
- routine: none of the above
Return one item per message that is not routine. "quote" must be copied exactly from that message's body.
"persons" are the people the signal concerns, as written in the messages (e.g. "Name (p-00123)").
Do not judge guilt; only report what the text says.

Messages (JSON):
"""


class Signal(BaseModel):
    row: int
    label: Literal["admission", "pressure", "bypass_instruction", "personal_benefit", "concealment", "routine"]
    quote: str
    persons: list[str] = []


class Reading(BaseModel):
    signals: list[Signal]


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


PERSON_ID_RE = re.compile(r"\bp-\d+\b")


def validate(reading: Reading, messages: list[dict]) -> list[Signal]:
    """Keep only signals whose row exists, whose label is not routine, and whose quote is in that body.

    Also verifies every entry in `persons`: only person strings whose `p-XXXXX` ID (or name) actually
    appears in that message's body, from, or to header are kept (prevents LLM-hallucinated person IDs
    from feeding S7's gate components).
    """
    by_row = {m["row"]: m for m in messages}
    kept = []
    for s in reading.signals:
        if s.label == "routine" or s.row not in by_row:
            continue
        msg = by_row[s.row]
        body = _squash(msg["body"])
        quote = _squash(s.quote)
        if not (quote and quote in body):
            continue
        # For self-incriminating / directive labels, never blame a passive `to` recipient unless mentioned in from/subject/body
        fields_to_check = ("from", "subject", "body") if s.label in ("admission", "concealment", "bypass_instruction") else ("from", "to", "subject", "body")
        haystack = _squash(" ".join(str(msg.get(k, "")) for k in fields_to_check))
        valid_ids = set(PERSON_ID_RE.findall(haystack))
        verified_persons: list[str] = []
        seen_persons: set[str] = set()
        for p in s.persons:
            pids = PERSON_ID_RE.findall(str(p))
            if pids:
                if len(pids) == 1:
                    if pids[0] in valid_ids and p not in seen_persons:
                        verified_persons.append(p)
                        seen_persons.add(p)
                else:
                    # Multiple IDs packed into one string: emit ONLY individually verified IDs (never leak a hallucinated ID)
                    for pid in pids:
                        if pid in valid_ids and pid not in seen_persons:
                            verified_persons.append(pid)
                            seen_persons.add(pid)
            else:
                name_sq = _squash(str(p))
                if name_sq and name_sq in haystack and p not in seen_persons:
                    verified_persons.append(p)
                    seen_persons.add(p)
        kept.append(s.model_copy(update={"persons": verified_persons}))
    return kept


def redact(text: str, secrets: list[str]) -> str:
    """Mask every secret (API key) that may appear in an error message before it reaches logs or summaries."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _google_generate(model: str, api_keys: list[str]) -> Callable[[str], str]:
    from google import genai  # imported lazily: only needed when a key is configured
    from google.genai import types

    def generate(prompt: str) -> str:
        last_error = None
        for key in api_keys:
            try:
                client = genai.Client(api_key=key)
                response = client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json", response_schema=Reading, temperature=0.0
                    ),
                )
                return response.text
            except Exception as exc:  # try the fallback key, then give up
                last_error = exc
        raise RuntimeError(redact(f"Gemini call failed: {type(last_error).__name__}: {last_error}", api_keys))

    return generate


class MessageReader:
    def __init__(self, model: str, api_keys: list[str], cache_path: Path, generate: Callable[[str], str] | None = None):
        self.model = model
        self.cache_path = cache_path
        self.available = bool(api_keys) or generate is not None
        self._generate = generate or (_google_generate(model, api_keys) if api_keys else None)
        self._cache: dict[str, str] = {}
        if cache_path.is_file():
            for line in cache_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    item = json.loads(line)
                    self._cache[item["key"]] = item["response"]
        self.calls = 0

    def read(self, messages: list[dict]) -> list[Signal]:
        """Messages: dicts with row, from, to, date, subject, body. Returns validated signals."""
        payload = [{k: m[k] for k in ("row", "from", "to", "date", "subject", "body")} for m in messages]
        prompt = PROMPT + json.dumps(payload, ensure_ascii=False, indent=1)
        key = hashlib.sha256((self.model + "\n" + prompt).encode()).hexdigest()
        if key not in self._cache:
            if self._generate is None:
                return []
            response = self._generate(prompt)
            self.calls += 1
            self._cache[key] = response
            with self.cache_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"key": key, "model": self.model, "response": response}) + "\n")
        try:
            reading = Reading.model_validate_json(self._cache[key])
        except ValidationError:
            return []
        return validate(reading, messages)

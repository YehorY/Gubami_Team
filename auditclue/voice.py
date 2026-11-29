"""Task 67: voice in the reviewer's path - Gradium text-to-speech (and speech-to-text for a spoken question).

The reviewer keeps their eyes on the documents while hearing the case: the briefing's facts read aloud, a new
human alert announced in one sentence, the operating agent's short spoken notes. Everything spoken is prepared for
the ear first (`ear_text`): amounts and dates as words, ids (doc-..., GJ-..., ACCT-..., p-...) never read out,
bracketed citations dropped, short `<break>` pauses between sections.

Gradium (docs.gradium.ai): `POST https://api.gradium.ai/api/speech/tts`, header `x-api-key`, JSON
{text, voice_id, output_format, only_audio: true, json_config: '{"padding_bonus": ...}'} -> raw audio bytes
(wav 48 kHz 16-bit mono, or opus in Ogg). Free plan: 1,500 characters per request, so longer text goes in chunks cut
at sentence ends and the wav chunks are joined. Speech-to-text: `POST /api/speech/asr` with the audio as the body,
`json_config={"language":"en"}` in the query -> NDJSON lines {"type": "text", "text": ...}.

The key (GRADIUM_API_KEY) is read here, on the server, and never leaves the process: no response, log line or
error message carries it. Every synthesis is cached on disk by sha256(text + voice + speed + format) in the export
dir (`out/<ds>/voice/`), so a re-listen costs nothing; calls to Gradium are capped per run (default 200) and logged
in voice/calls.jsonl (time, characters, cached/ok - never the text's audio or the key).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import threading
import time
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

API_BASE = os.environ.get("GRADIUM_API_BASE") or "https://api.gradium.ai/api"
TTS_PATH = "/speech/tts"
ASR_PATH = "/speech/asr"
DEFAULT_VOICE = "Bla6SbVMczYnOhfK"  # "Marlowe" (en-us) from Gradium's flagship voices
VOICES = {"marlowe": "Bla6SbVMczYnOhfK", "warren": "2rvLkgYrTjtRKncj", "lydia": "So1JQqkLvBzUhTIP"}
FORMATS = {"wav": "audio/wav", "opus": "audio/ogg"}
CHUNK_CHARS = 1400  # under the free plan's 1,500 characters per session
MAX_CALLS = 200
TIMEOUT_S = 45.0  # read: a 1,400-character synthesis took 31 s live; connecting gets CONNECT_S
CONNECT_S = 5.0
FAIL_PAUSE_S = 30.0  # after a failure, no call to Gradium for this long (a hanging Gradium never stalls review)
VOICE_DIR = "voice"
CALLS_LOG = "calls.jsonl"
SAID_LOG = "said.jsonl"
SAY_MAX = 400
BREAK = ' <break time="0.6s" /> '


class VoiceUnavailable(Exception):
    """No key, the cap is spent, or Gradium failed: the route answers 503 voice_unavailable with this reason."""


# ---------------------------------------------------------------- numbers and dates as words

_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
         "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
_SCALES = [(10**12, "trillion"), (10**9, "billion"), (10**6, "million"), (1000, "thousand")]
_ORD = {"one": "first", "two": "second", "three": "third", "five": "fifth", "eight": "eighth", "nine": "ninth",
        "twelve": "twelfth"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
CURRENCY = {"USD": ("dollar", "dollars"), "EUR": ("euro", "euros"), "GBP": ("pound", "pounds"),
            "CHF": ("franc", "francs"), "CAD": ("dollar", "dollars"), "AUD": ("dollar", "dollars"),
            "$": ("dollar", "dollars"), "€": ("euro", "euros"), "£": ("pound", "pounds")}


def number_words(n: int) -> str:
    """0 -> "zero", 42389 -> "forty-two thousand three hundred eighty-nine" (US style, no "and")."""
    n = int(n)
    if n < 0:
        return "minus " + number_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("-" + _ONES[n % 10] if n % 10 else "")
    if n < 1000:
        return _ONES[n // 100] + " hundred" + (" " + number_words(n % 100) if n % 100 else "")
    for size, word in _SCALES:
        if n >= size:
            head, rest = divmod(n, size)
            return number_words(head) + " " + word + (" " + number_words(rest) if rest else "")
    raise AssertionError(n)


def ordinal_words(n: int) -> str:
    words = number_words(n)
    head, sep, last = words.rpartition("-") if "-" in words.split(" ")[-1] else words.rpartition(" ")
    if last in _ORD:
        last = _ORD[last]
    elif last.endswith("y"):
        last = last[:-1] + "ieth"
    else:
        last += "th"
    return head + sep + last


def year_words(y: int) -> str:
    if 2000 <= y < 2010:
        return number_words(y)
    if 1100 <= y < 2100:
        hi, lo = divmod(y, 100)
        return number_words(hi) + " " + ("hundred" if lo == 0 else ("oh " + _ONES[lo] if lo < 10 else number_words(lo)))
    return number_words(y)


def amount_words(value: float, currency: str | None = "USD") -> str:
    """42389.80 USD -> "forty-two thousand three hundred eighty-nine dollars eighty"; 12600 -> "twelve thousand six
    hundred dollars"; an unknown currency is left out (just the number)."""
    cents_total = round(abs(float(value)) * 100)
    whole, cents = divmod(cents_total, 100)
    one, many = CURRENCY.get((currency or "").strip().upper() if currency not in ("$", "€", "£") else currency,
                             ("", ""))
    sign = "minus " if value < 0 else ""
    if whole == 0 and cents and one:
        return f"{sign}{number_words(cents)} cent{'s' if cents != 1 else ''}"
    out = sign + number_words(whole)
    if one:
        out += " " + (one if whole == 1 else many)
    if cents:
        out += " " + (number_words(cents) if one else "point " + " ".join(_ONES[int(c)] for c in f"{cents:02d}"))
    return out


def round_amount_words(value: float, currency: str | None = "USD") -> str:
    """For a one-sentence alert: 42389.80 -> "forty-two thousand dollars"; below 10,000 to the dollar."""
    v = abs(float(value))
    if v >= 10_000:
        v = round(v / 1000) * 1000
    else:
        v = round(v)
    return amount_words(v, currency)


def date_words(year: int, month: int, day: int) -> str:
    return f"{MONTHS[month - 1]} {ordinal_words(day)}, {year_words(year)}"


# ---------------------------------------------------------------- text for the ear

_MON = {m[:3].lower(): i + 1 for i, m in enumerate(MONTHS)}
_MON_RE = r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:T[\d:.]+(?:Z|[+-]\d{2}:?\d{2})?)?\b")
DMY_DATE = re.compile(rf"\b(\d{{1,2}}) {_MON_RE},? (\d{{4}})\b")
MDY_DATE = re.compile(rf"\b{_MON_RE} (\d{{1,2}}),? (\d{{4}})\b")
CUR = r"(USD|EUR|GBP|CHF|CAD|AUD)"
NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d+"
AMOUNT_AFTER = re.compile(rf"(?<![\w.])({NUM}) ?{CUR}\b")
AMOUNT_BEFORE = re.compile(rf"(?:\b{CUR} ?|([$€£]) ?)({NUM})(?![\w])")
DOC_ID = re.compile(r"\bdoc-[0-9a-f]{20}\b")
PERSON_ID = re.compile(r"\bp-\d{3,}\b")
ENTRY_ID = re.compile(r"(?:\bentry\s+)?\b(?:GJ|AP|AR|PR|JE|PO|INV|CD|CR)-[\dA-Z-]*(\d{4})(?![\w-])")
ACCOUNT_ID = re.compile(r"(?:\baccount\s+)?\bACCT-[\dA-Z-]*(\d{4})(?![\w-])", re.IGNORECASE)
MONTH_ABBR = re.compile(r"\b(Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?(?=[\s\d–-]|$)")
PAREN_ID = re.compile(r"\s*\(\s*(?:p-\d{3,}|[HF]-\d{2,}|doc-[0-9a-f]{20})\s*\)")
OTHER_ID = re.compile(r"\b(?:[HF]-\d{2,}|A-[0-9a-f]{10}|ev-[\w-]+|R-[\w-]+)\b")
EMPLOYEE_NO = re.compile(r"\bemployee (?:no\.?|number|#) ?(\d{4,})\b", re.IGNORECASE)
BRACKETS = re.compile(r"\s*\[[^\]]*\]")
EMPTY_PARENS = re.compile(r"\s*\(\s*[,;]?\s*\)")
TAG = re.compile(r"<[^>]*>")


def _amount(match: re.Match, number_group: int, currency: str | None) -> str:
    raw = match.group(number_group).replace(",", "")
    return amount_words(float(raw), currency)


def _plain_number(raw: str) -> str:
    clean = raw.replace(",", "")
    if "." in clean:
        whole, frac = clean.split(".", 1)
        frac = frac.rstrip("0")
        return number_words(int(whole)) + (" point " + " ".join(_ONES[int(c)] for c in frac) if frac else "")
    return number_words(int(clean))


def _date_or_text(m: re.Match, year: int, month: int, day: int) -> str:
    """A date in words; an impossible date (2025-13-45) is left as written, never a crash."""
    try:
        import datetime as _dt

        _dt.date(year, month, day)
    except ValueError:
        return m.group(0)
    return date_words(year, month, day)


def _digits(s: str) -> str:
    return " ".join(_ONES[int(c)] for c in s)


def ear_text(text: str, *, currency: str | None = "USD", names: dict[str, str] | None = None) -> str:
    """One piece of text, ready to be spoken: no tags, no bracketed citations, no ids, amounts and dates in words.

    Ids are set aside first (replaced by digit-free placeholders holding their spoken form), so no id rule can touch
    an amount, and no number rule can touch an id; then dates, amounts and counts are spoken; then the ids' spoken
    forms come back."""
    names = names or {}
    held: list[str] = []

    def hold(spoken: str) -> str:
        held.append(spoken)
        return f"\ue000{chr(0xE100 + len(held) - 1)}\ue001"

    t = TAG.sub(" ", str(text or ""))
    t = BRACKETS.sub("", t)
    t = PAREN_ID.sub("", t)
    t = DOC_ID.sub("", t)
    t = PERSON_ID.sub(lambda m: hold(names.get(m.group(0)) or "another employee"), t)
    t = ENTRY_ID.sub(lambda m: hold(f"entry ending {_digits(m.group(1))}"), t)
    t = ACCOUNT_ID.sub(lambda m: hold(f"account ending {_digits(m.group(1))}"), t)
    t = OTHER_ID.sub("", t)
    t = EMPLOYEE_NO.sub(lambda m: hold(f"employee number ending {_digits(m.group(1)[-4:])}"), t)
    # dates, then amounts with a currency, then amounts without one (two decimals are money here), then counts
    t = ISO_DATE.sub(lambda m: _date_or_text(m, int(m.group(1)), int(m.group(2)), int(m.group(3))), t)
    t = DMY_DATE.sub(lambda m: _date_or_text(m, int(m.group(3)), _MON[m.group(2)[:3].lower()], int(m.group(1))), t)
    t = MDY_DATE.sub(lambda m: _date_or_text(m, int(m.group(3)), _MON[m.group(1)[:3].lower()], int(m.group(2))), t)
    t = AMOUNT_AFTER.sub(lambda m: _amount(m, 1, m.group(2)), t)
    t = AMOUNT_BEFORE.sub(lambda m: _amount(m, 3, m.group(1) or m.group(2)), t)
    t = MONTH_ABBR.sub(lambda m: MONTHS[_MON[m.group(1)[:3].lower()] - 1], t)
    t = re.sub(r"(?<![\w.-])(\d{1,3}(?:,\d{3})+\.\d\d|\d+\.\d\d)(?![\w-])",
               lambda m: amount_words(float(m.group(1).replace(",", "")), currency), t)
    t = re.sub(rf"(?<![\w.-])({NUM})(?![\w-])", lambda m: m.group(0) if re.fullmatch(r"(19|20)\d\d", m.group(0))
               else _plain_number(m.group(0)), t)
    t = re.sub("\ue000(.)\ue001", lambda m: held[ord(m.group(1)) - 0xE100], t)
    t = t.replace("_", " ").replace("–", " to ").replace("—", ", ").replace("·", ",")
    t = EMPTY_PARENS.sub("", t)
    t = re.sub(r"\(\s*,\s*", "(", t)
    t = re.sub(r"\s+([,.;:!?)])", r"\1", t)
    t = re.sub(r"([,;:])(\s*[,;:])+", r"\1", t)
    t = re.sub(r",\s*\.", ".", t)
    return " ".join(t.split()).strip()


def join_sections(sections: list[str]) -> str:
    """Sections (already ear text) with a short pause between them; Gradium wants a space on both sides."""
    parts = [s.strip() for s in sections if s and s.strip()]
    return BREAK.join(parts)


def words_of(text: str) -> int:
    return len(TAG.sub(" ", text).split())


SENTENCE_END = re.compile(r"(?<=[.!?])(?<!\b[A-Z]\.)(?<!\bno\.)(?<!\bvs\.)\s+(?=[A-Z])")


def _first_sentence(text: str, max_words: int = 30) -> str:
    text = " ".join(str(text or "").split())
    cut = SENTENCE_END.split(text, maxsplit=1)[0]
    words = cut.split()
    if len(words) > max_words:
        cut = " ".join(words[:max_words]).rstrip(",;:") + "."
    return cut if cut.endswith((".", "!", "?")) else cut + "."


STATUS_WORDS = {
    "ready": "ready for your review", "accused": "already sent", "held": "held on an open check",
    "strong_candidate": "a strong candidate, waiting for your promotion decision",
    "accomplice_candidate": "an accomplice candidate", "open": "still being investigated",
    "cleared": "cleared by the documents", "merged": "part of another finding",
}


def _clause(text: str, max_words: int) -> str:
    """The first clause of a summary, without asides in parentheses: what a listener can hold."""
    text = re.sub(r"\s*\([^()]*\)", "", str(text or ""))
    head = re.split(r";|, while |, whereas ", text, maxsplit=1)[0]
    return _first_sentence(head if len(head.split()) >= 6 else text, max_words)


def spoken_facts(det: dict, names: dict[str, str] | None = None) -> str:
    """The deterministic briefing as about a minute of speech (who, role, allegation, scale, the three elements in one
    sentence each, who is not to blame, what the reviewer is asked to do). `names`: person id -> name, so an id in
    a summary is spoken as the person's name."""
    cur = (det.get("scale") or {}).get("currency") or "USD"
    names = dict(names or {})
    if det.get("person_id") and det.get("name"):
        names[det["person_id"]] = det["name"]
    for c in det.get("not_to_blame") or []:
        who = str(c.get("text") or "").split(":", 1)[0]
        for pid in c.get("person_ids") or []:
            names.setdefault(pid, who)
    ear = lambda s: ear_text(s, currency=cur, names=names)  # noqa: E731
    name = det.get("name") or "No one yet"
    head = f"Case briefing. {name}" + (f", {det['role']}" if det.get("role") else "") + \
        f". This case is {STATUS_WORDS.get(det.get('status'), str(det.get('status') or 'open').replace('_', ' '))}."
    sections = [ear(head), ear("What is alleged: " + _first_sentence(det.get("alleged") or "", 45))]
    scale = det.get("scale") or {}
    if scale.get("sentence"):
        sentence = re.sub(r"\(([^()]*)\)", lambda m: ("from " if "–" in m.group(1) else "in ") + m.group(1),
                          scale["sentence"])
        sections.append(ear("Scale: " + _clause(sentence, 30)))
    elif scale.get("amount") is not None:
        bits = f"Scale: {amount_words(scale['amount'], cur)}"
        if scale.get("entries"):
            n = int(scale["entries"])
            bits += f" over {number_words(n)} entr{'y' if n == 1 else 'ies'}"
        first, last = (scale.get("period") or [None, None])[:2]
        if first and last and first != last:
            bits += f", from {ear(first)} to {ear(last)}"
        elif first:
            bits += f", on {ear(first)}"
        sections.append(bits + ".")
    els = []
    for e in det.get("elements") or []:
        if e.get("found") and e.get("summary"):
            summary = re.sub(r"^[^:]{0,80}\)\s*:\s*", "", str(e["summary"]))
            summary = re.sub(rf"^{re.escape(e['label'])}\s*:\s*", "", summary)
            els.append(ear(f"{e['label']}: " + _clause(summary, 26)))
        else:
            els.append(f"{e.get('label')}: not found in the documents.")
    if els:
        sections.append(" ".join(els))
    cleared = det.get("not_to_blame") or []
    if cleared:
        sections.append(ear("Not to blame: " + " ".join(_clause(c.get("text") or "", 26) for c in cleared[:2])))
    if det.get("asked"):
        sections.append(ear("You are asked to: " + _first_sentence(det["asked"], 40)))
    return join_sections(sections)


def spoken_ai(ai: dict | None, *, currency: str = "USD", names: dict[str, str] | None = None) -> str | None:
    """The AI part, if any, introduced as what it is."""
    if not ai or not ai.get("explanation"):
        return None
    ear = lambda s: ear_text(s, currency=currency, names=names)  # noqa: E731
    sections = ["AI briefing, not evidence.", ear(" ".join(s.get("text") or "" for s in ai["explanation"]))]
    if ai.get("checks"):
        sections.append(ear("Things to check: " + " ".join(s.get("text") or "" for s in ai["checks"])))
    if ai.get("innocent_explanation"):
        sections.append(ear("The strongest innocent explanation: " +
                            " ".join(s.get("text") or "" for s in ai["innocent_explanation"])))
    return join_sections(sections)


def alert_kind(alert: dict) -> str:
    key = str(alert.get("key") or "")
    if key:
        return key.split(":", 1)[0]
    msg = str(alert.get("message") or "")
    for kind, pattern in (("ready", r" is ready"), ("authorise", r"approved but not authorised"),
                          ("unknown_send", r"unknown outcome"), ("sent", r"^sent:"), ("withdrawn", r"^withdrawn:"),
                          ("candidate", r"candidate: decide"), ("register_hold", r"held on an unreadable register"),
                          ("ingest_stop", r"^ingest stopped"), ("stopped", r"stopped buying")):
        if re.search(pattern, msg):
            return kind
    return "stale" if (alert.get("case") or {}).get("finding_id") else "other"


def alert_sentence(alert: dict, currency: str = "USD") -> str:
    """One or two short sentences for an open alert, e.g. "Cyrus C. Halworth is ready for your review. Forty-two
    thousand dollars documented over three payments." Never an id."""
    case = alert.get("case") or {}
    who = case.get("person") or "A case"
    kind = alert_kind(alert)
    first = {
        "ready": f"{who} is ready for your review.",
        "authorise": f"{who} is approved and waits for your authorisation with the SMS code.",
        "stale": f"{who}: the approval is for an earlier text. Please approve the current text again.",
        "unknown_send": f"The send to {who} has an unknown outcome. Please check it.",
        "sent": f"The accusation of {who} was sent.",
        "withdrawn": f"The accusation of {who} was withdrawn.",
        "candidate": f"{who} is a {'n accomplice' if 'accomplice' in str(alert.get('message')) else ' strong'} "
                     "candidate. Please decide on promotion.".replace("a n accomplice", "an accomplice")
                     .replace("a  strong", "a strong"),
        "register_hold": f"{who} is held on an unreadable register. Please look at it.",
        "ingest_stop": "Ingest has stopped and needs a setting from you.",
        "stopped": "The loop stopped buying. Please decide whether to resume.",
        "units_mismatch": "The server's unit count differs from ours.",
        "heartbeat_lost": "The loop has stopped ticking.",
        "gemini_failures": "The document reader is failing.",
        "paused": "A finder was paused.",
    }.get(kind) or ear_text(_first_sentence(alert.get("message") or "Something needs you.", 20), currency=currency)
    second = ""
    if case.get("amount") is not None and kind in ("ready", "authorise", "stale", "candidate", "register_hold",
                                                    "unknown_send"):
        amount = round_amount_words(case["amount"], currency)
        second = amount[0].upper() + amount[1:]
        if case.get("entries"):
            n = int(case["entries"])
            second += f" documented over {number_words(n)} payment{'s' if n != 1 else ''}"
        else:
            second += " documented"
        second += "."
    if alert.get("level") == "urgent" and kind not in ("unknown_send",):
        first = "Urgent. " + first
    return ear_text((first + " " + second).strip(), currency=currency)


# ---------------------------------------------------------------- the Gradium client


def chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Text cut at sentence ends (or breaks) into pieces of at most `limit` characters."""
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    pieces = re.split(r"(?<=[.!?])(?<!\b[A-Z]\.)\s+|\s(?=<break )", text)
    out, cur = [], ""
    for p in pieces:
        while len(p) > limit:  # one sentence longer than a chunk: cut at a space
            cut = p.rfind(" ", 0, limit)
            cut = cut if cut > 0 else limit
            if cur:
                out.append(cur)
                cur = ""
            out.append(p[:cut].strip())
            p = p[cut:].strip()
        if cur and len(cur) + len(p) + 1 > limit:
            out.append(cur)
            cur = p
        else:
            cur = f"{cur} {p}".strip()
    if cur:
        out.append(cur)
    return [c.strip() for c in out if c and c.strip()]


def join_wav(parts: list[bytes]) -> bytes:
    if len(parts) == 1:
        return parts[0]
    frames, params = [], None
    for p in parts:
        with wave.open(io.BytesIO(p)) as w:
            params = params or w.getparams()
            frames.append(w.readframes(w.getnframes()))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams(params)
        for f in frames:
            out.writeframes(f)
    return buf.getvalue()


def silent_wav(seconds: float = 0.5, rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\0\0" * int(seconds * rate))
    return buf.getvalue()


def wav_seconds(data: bytes) -> float | None:
    try:
        with wave.open(io.BytesIO(data)) as w:
            return w.getnframes() / float(w.getframerate())
    except (wave.Error, EOFError):
        return None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def gradium_key(env_file: Path | None = None) -> str:
    key = os.environ.get("GRADIUM_API_KEY") or ""
    if not key:
        try:
            from dotenv import dotenv_values

            from auditclue.config import REPO_ROOT

            key = dotenv_values(env_file or REPO_ROOT / ".env").get("GRADIUM_API_KEY") or ""
        except Exception:  # noqa: BLE001 - no .env: no voice
            key = ""
    return key.strip()


class Voice:
    """One per export dir (the API server's, or the MCP server's). Thread-safe. `transport`: an httpx transport for
    tests; `key`: the Gradium key (None reads GRADIUM_API_KEY from the environment or .env)."""

    def __init__(self, export_dir: Path, *, key: str | None = None, transport: httpx.BaseTransport | None = None,
                 max_calls: int = MAX_CALLS, timeout_s: float = TIMEOUT_S, base_url: str = API_BASE,
                 run_id: str = "", clock=time.time) -> None:
        self.clock = clock
        self._failed_at: float | None = None
        self.dir = Path(export_dir) / VOICE_DIR
        self._key = key if key is not None else gradium_key()
        self.transport = transport
        self.max_calls = max_calls
        self.timeout_s = timeout_s
        self.base_url = base_url.rstrip("/")
        self.run_id = run_id
        self._lock = threading.Lock()
        self._calls: int | None = None

    def __repr__(self) -> str:  # never the key
        return f"Voice(dir={self.dir.name!r}, key={'set' if self._key else 'missing'})"

    @property
    def available(self) -> bool:
        return bool(self._key)

    @staticmethod
    def cache_key(text: str, voice: str, speed: float, fmt: str) -> str:
        return hashlib.sha256(f"{text}\x00{voice}\x00{speed:.2f}\x00{fmt}".encode()).hexdigest()

    def cache_path(self, text: str, *, voice: str = DEFAULT_VOICE, speed: float = 1.0, fmt: str = "wav") -> Path:
        return self.dir / f"{self.cache_key(text, voice, speed, fmt)}.{'ogg' if fmt == 'opus' else fmt}"

    def calls_used(self) -> int:
        if self._calls is None:
            try:
                rows = [json.loads(line) for line in (self.dir / CALLS_LOG).read_text(encoding="utf-8").splitlines()
                        if line.strip()]
            except (OSError, ValueError):
                rows = []
            self._calls = sum(1 for r in rows if r.get("called") and r.get("ok"))  # a failed call is refunded
        return self._calls

    def _log(self, row: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / CALLS_LOG).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": _now(), "run_id": self.run_id, **row}) + "\n")

    def _post(self, client: httpx.Client, body: dict) -> bytes:
        last = "no answer"
        for attempt in range(2):  # one retry
            try:
                response = client.post(self.base_url + TTS_PATH, json=body,
                                       headers={"x-api-key": self._key, "content-type": "application/json"})
            except httpx.TimeoutException as error:
                if isinstance(error, httpx.ConnectTimeout):
                    last = "Gradium is unreachable (ConnectTimeout)"
                    continue
                raise VoiceUnavailable(f"Gradium did not answer in time ({type(error).__name__})") from None
            except httpx.HTTPError as error:
                last = f"Gradium is unreachable ({type(error).__name__})"
                continue
            if response.status_code == 200 and response.content and \
                    not response.headers.get("content-type", "").startswith(("application/json", "text/")):
                return response.content
            last = f"Gradium answered {response.status_code}"
            if response.status_code in (400, 401, 403, 404, 422):
                break
            if attempt == 0:
                time.sleep(0.5)
        raise VoiceUnavailable(last)

    def speak(self, text: str, *, voice: str = DEFAULT_VOICE, speed: float = 1.0, fmt: str = "wav",
              kind: str = "say") -> tuple[bytes, bool]:
        """(audio bytes, cached). `text` is spoken as given (prepare it with `ear_text`). Raises VoiceUnavailable."""
        text = " ".join(str(text or "").split())
        if not text:
            raise ValueError("nothing to say")
        if fmt not in FORMATS:
            raise ValueError(f"format: one of {', '.join(FORMATS)}")
        voice = VOICES.get(voice.lower(), voice) if voice else DEFAULT_VOICE
        speed = min(1.5, max(0.6, float(speed)))
        path = self.cache_path(text, voice=voice, speed=speed, fmt=fmt)
        try:
            return path.read_bytes(), True
        except OSError:
            pass
        if not self._key:
            raise VoiceUnavailable("no Gradium key is configured (GRADIUM_API_KEY)")
        self._check_pause()
        pieces = chunks(text)
        if fmt != "wav" and len(pieces) > 1:
            fmt_req = "wav"  # only wav chunks can be joined; the caller gets wav
        else:
            fmt_req = fmt
        with self._lock:
            used = self.calls_used()
            if used + len(pieces) > self.max_calls:
                raise VoiceUnavailable(f"the {self.max_calls} voice calls of this run are used")
            self._calls = used + len(pieces)
        audio: list[bytes] = []
        padding = round(-(speed - 1.0) * 4, 2)
        done = 0
        with httpx.Client(timeout=httpx.Timeout(self.timeout_s, connect=CONNECT_S), transport=self.transport) as client:
            for piece in pieces:
                body = {"text": piece, "voice_id": voice, "output_format": fmt_req, "only_audio": True}
                if padding:
                    body["json_config"] = json.dumps({"padding_bonus": padding})
                try:
                    audio.append(self._post(client, body))
                except VoiceUnavailable as error:
                    self._log({"called": True, "kind": kind, "chars": len(piece), "ok": False, "why": str(error)})
                    with self._lock:  # refund what was not spent, and pause
                        self._calls = (self._calls or 0) - (len(pieces) - done)
                        self._failed_at = self.clock()
                    raise
                done += 1
                self._log({"called": True, "kind": kind, "chars": len(piece), "ok": True,
                           "bytes": len(audio[-1]), "voice": voice, "format": fmt_req})
        data = join_wav(audio) if fmt_req == "wav" else audio[0]
        path = self.cache_path(text, voice=voice, speed=speed, fmt=fmt)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
        return data, False

    def _check_pause(self) -> None:
        if self._failed_at is not None:
            left = FAIL_PAUSE_S - (self.clock() - self._failed_at)
            if left > 0:
                raise VoiceUnavailable(f"Gradium failed just now; voice is paused for {int(left) + 1} s")

    def transcribe(self, audio: bytes, content_type: str = "audio/wav", language: str = "en") -> str:
        """Gradium speech-to-text (REST): the transcript, or VoiceUnavailable. Counts against the same cap."""
        if not self._key:
            raise VoiceUnavailable("no Gradium key is configured (GRADIUM_API_KEY)")
        if not audio:
            raise ValueError("no audio")
        ctype = content_type.split(";")[0].strip().lower()
        fmt = {"audio/wav": "wav", "audio/x-wav": "wav", "audio/ogg": "opus", "audio/opus": "opus",
               "audio/pcm": "pcm"}.get(ctype)
        if fmt is None:
            raise ValueError("audio: wav or ogg/opus")
        self._check_pause()
        with self._lock:
            used = self.calls_used()
            if used + 1 > self.max_calls:
                raise VoiceUnavailable(f"the {self.max_calls} voice calls of this run are used")
            self._calls = used + 1

        def fail(why: str) -> VoiceUnavailable:
            self._log({"called": True, "kind": "stt", "bytes_in": len(audio), "ok": False, "why": why})
            with self._lock:
                self._calls = (self._calls or 1) - 1
                self._failed_at = self.clock()
            return VoiceUnavailable(why)

        try:
            with httpx.Client(timeout=httpx.Timeout(self.timeout_s, connect=CONNECT_S),
                              transport=self.transport) as client:
                response = client.post(self.base_url + ASR_PATH, content=audio,
                                       params={"json_config": json.dumps({"language": language}),
                                               "input_format": fmt},
                                       headers={"x-api-key": self._key, "content-type": ctype})
        except httpx.HTTPError as error:
            raise fail(f"Gradium is unreachable ({type(error).__name__})") from None
        if response.status_code != 200:
            raise fail(f"Gradium answered {response.status_code}")
        words = []
        for line in response.text.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("type") == "text" and msg.get("text"):
                words.append(str(msg["text"]))
            elif msg.get("type") == "error":
                raise fail("Gradium could not transcribe the audio")
        self._log({"called": True, "kind": "stt", "bytes_in": len(audio), "ok": True})
        return " ".join(" ".join(words).split())

    # -- the operating agent's spoken notes
    def record_said(self, text: str) -> dict:
        self.dir.mkdir(parents=True, exist_ok=True)
        row = {"say_id": "S-" + hashlib.sha256(f"{_now()}{text}{time.time_ns()}".encode()).hexdigest()[:10],
               "at": _now(), "text": text}
        with (self.dir / SAID_LOG).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def said(self, limit: int = 20) -> list[dict]:
        try:
            lines = (self.dir / SAID_LOG).read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines[-limit:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("say_id") and row.get("text"):
                out.append({"say_id": str(row["say_id"]), "at": str(row.get("at")), "text": str(row["text"])[:SAY_MAX]})
        return out


def clean_say(text: Any) -> str:
    """The agent's own line: one line, no tags (a `<break>` the agent wrote is dropped too), at most 400 chars."""
    if not isinstance(text, str):
        raise ValueError("text: a string")
    text = " ".join(TAG.sub(" ", text).split())
    if not text or len(text) > SAY_MAX:
        raise ValueError(f"text: 1 to {SAY_MAX} characters")
    return text


# ---------------------------------------------------------------- the API routes

SAY_INTERVAL_S = 3.0  # between two uncached /voice/say syntheses
SAY_MAX_PER_RUN = 60
ASK_AUDIO_MAX_BYTES = 700_000  # base64 in a JSON body under the server's 1 MiB cap


def _audio_response(data: bytes, fmt: str, cached: bool, text: str):
    from fastapi.responses import Response

    media = FORMATS.get(fmt, "audio/wav")
    if fmt == "opus" and data[:4] == b"RIFF":  # joined chunks come back as wav
        media = "audio/wav"
    return Response(content=data, media_type=media,
                    headers={"Cache-Control": "no-store", "X-Voice-Cached": "1" if cached else "0",
                             "X-Voice-Words": str(words_of(text)), "X-Voice-By": "Gradium"})


def person_names(snapshot: dict) -> dict[str, str]:
    return {n["person_id"]: n["label"] for n in snapshot.get("nodes") or []
            if n.get("kind") == "person" and n.get("person_id") and n.get("label")}


def briefing_script(brief: dict, part: str, names: dict[str, str] | None = None) -> str | None:
    """The text spoken for a briefing (`Briefer.brief` output): facts, ai or all. None: nothing for that part."""
    det = brief["deterministic"]
    names = dict(names or {})
    if det.get("person_id") and det.get("name"):
        names[det["person_id"]] = det["name"]
    facts = spoken_facts(det, names)
    ai = spoken_ai(brief.get("ai"), currency=(det.get("scale") or {}).get("currency") or "USD", names=names)
    if part == "facts":
        return facts
    if part == "ai":
        return ai
    return join_sections([facts, ai]) if ai else facts


def find_alert(snapshot: dict, alert_id: str) -> dict | None:
    """An open alert by id: the alerts file of the dataset (with its key) first, else the snapshot's mirror."""
    dataset = snapshot.get("dataset")
    if dataset in ("practice", "final"):
        try:
            from auditclue import alerts as alerts_module

            for a in alerts_module.open_alerts(dataset):
                if a.get("id") == alert_id:
                    return {**a, "alert_id": a["id"]}
        except Exception:  # noqa: BLE001 - the snapshot's mirror stands
            pass
    for a in snapshot.get("alerts") or []:
        if a.get("alert_id") == alert_id:
            return a
    return None


def install_routes(app, served_snapshot, run_dir: Path, documents_dir: Path, voice: "Voice | None", clock,
                   api_error) -> None:
    """The voice routes on the API server (auditclue.api.create_app); bearer auth is the server's middleware.
    `voice`: a Voice (tests inject a fake transport), or None for Gradium with GRADIUM_API_KEY."""
    from fastapi import Body
    from fastapi.responses import JSONResponse

    from auditclue.briefing import Briefer, RateLimited

    state: dict[str, Any] = {"voice": voice, "last_say": -1e18, "says": None}
    lock = threading.Lock()

    def get_voice() -> Voice:
        with lock:
            if state["voice"] is None:
                state["voice"] = Voice(run_dir)
            return state["voice"]

    def fmt_of(value: str | None) -> str:
        value = (value or "wav").lower()
        if value not in FORMATS:
            raise api_error(422, "invalid_request", "format: wav or opus.")
        return value

    def speak(text: str, fmt: str, kind: str):
        try:
            data, cached = get_voice().speak(text, fmt=fmt, kind=kind)
        except VoiceUnavailable as exc:
            raise api_error(503, "voice_unavailable", f"Voice is unavailable: {exc}.") from None
        return _audio_response(data, fmt, cached, text)

    def case_key(hypothesis_id: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", hypothesis_id):
            raise api_error(404, "not_found", "No such case.")
        return hypothesis_id

    @app.get("/cases/{hypothesis_id}/briefing/audio")
    def get_briefing_audio(hypothesis_id: str, part: str = "facts", person: str | None = None,
                           format: str = "wav"):  # noqa: A002 - the query parameter's name
        if part not in ("facts", "ai", "all"):
            raise api_error(422, "invalid_request", "part: facts, ai or all.")
        fmt = fmt_of(format)
        snap = served_snapshot()
        try:  # the AI part only if it was generated already (llm=None never calls Gemini from here)
            brief = Briefer(run_dir, documents_dir, llm=None).brief(snap, case_key(hypothesis_id), person,
                                                                     ai=part != "facts")
        except KeyError:
            raise api_error(404, "not_found", f"No case {hypothesis_id}.") from None
        text = briefing_script(brief, part, person_names(snap))
        if not text:
            raise api_error(404, "no_ai_briefing", "There is no AI briefing for this case yet: open Brief me first.")
        return speak(text, fmt, f"briefing_{part}")

    @app.get("/voice/alert/{alert_id}")
    def get_alert_audio(alert_id: str, format: str = "wav"):  # noqa: A002
        fmt = fmt_of(format)
        if not re.fullmatch(r"A-[0-9a-f]{10}", alert_id):
            raise api_error(404, "not_found", "No such alert.")
        snap = served_snapshot()
        alert = find_alert(snap, alert_id)
        if alert is None or alert.get("who") != "human" or alert.get("resolved_at"):
            raise api_error(404, "not_found", f"No open human alert {alert_id}.")
        currency = (snap.get("labels") or {}).get("currency") or "USD"
        return speak(alert_sentence(alert, currency), fmt, "alert")

    @app.post("/voice/say")
    def post_say(body: dict = Body(...), format: str = "wav"):  # noqa: B008, A002
        fmt = fmt_of(format)
        try:
            text = clean_say(body.get("text") if isinstance(body, dict) else None)
        except ValueError as exc:
            raise api_error(422, "invalid_request", f"{exc}.") from None
        v = get_voice()
        snap = served_snapshot()
        spoken = ear_text(text, currency=(snap.get("labels") or {}).get("currency") or "USD")
        replay = isinstance(body, dict) and body.get("replay") is True
        # a new announced line is limited even when its audio is cached (said.jsonl must not flood); a replay of a
        # cached line (the board's announcer) is free; a replay that is not cached is limited like a new line
        if not replay or not v.cache_path(spoken, fmt=fmt).exists():
            with lock:
                now = clock()
                if now - state["last_say"] < SAY_INTERVAL_S:
                    wait = max(1, int(SAY_INTERVAL_S - (now - state["last_say"]) + 0.999))
                    raise api_error(429, "voice_rate_limited", f"One new spoken line per {SAY_INTERVAL_S:g} s; "
                                    f"wait {wait} s.", {"Retry-After": str(wait)})
                if state["says"] is None:
                    state["says"] = sum(1 for _ in v.said(10**6))
                if state["says"] >= SAY_MAX_PER_RUN:
                    raise api_error(429, "voice_cap_reached", f"The {SAY_MAX_PER_RUN} spoken lines of this run are "
                                                              "used.")
                state["last_say"] = now
        response = speak(spoken, fmt, "say")
        if not replay:
            with lock:
                v.record_said(text)
                state["says"] = (state["says"] or 0) + 1
        return response

    @app.get("/voice/said")
    def get_said() -> JSONResponse:
        """The operating agent's last spoken lines (the board's announcer plays the new ones)."""
        return JSONResponse({"said": get_voice().said(20), "available": get_voice().available},
                            headers={"Cache-Control": "no-store"})

    @app.post("/cases/{hypothesis_id}/ask/audio")
    def post_ask_audio(hypothesis_id: str, body: dict = Body(...)) -> JSONResponse:  # noqa: B008
        """A spoken question: {audio_base64, content_type (audio/wav or audio/ogg), person?} - JSON like every POST
        (the server's CSRF rule). Gradium speech-to-text, then the briefing's own ask (same rules, same limit)."""
        import base64
        import binascii

        key = case_key(hypothesis_id)
        body = body if isinstance(body, dict) else {}
        try:
            audio = base64.b64decode(str(body.get("audio_base64") or ""), validate=True)
        except (binascii.Error, ValueError):
            audio = b""
        if not audio or len(audio) > ASK_AUDIO_MAX_BYTES:
            raise api_error(422, "invalid_request", f"audio_base64: 1 byte to {ASK_AUDIO_MAX_BYTES // 1000} kB of "
                                                    "audio.")
        try:
            transcript = get_voice().transcribe(audio, str(body.get("content_type") or "audio/wav"))
        except ValueError as exc:
            raise api_error(415, "unsupported_audio", f"{exc}.") from None
        except VoiceUnavailable as exc:
            raise api_error(503, "voice_unavailable", f"Voice is unavailable: {exc}.") from None
        if not transcript:
            return JSONResponse({"transcript": "", "answer": None, "note": "Nothing was heard; type the question."},
                                headers={"Cache-Control": "no-store"})
        ask = getattr(app.state, "briefing_ask", None)
        if ask is None:
            raise api_error(503, "briefing_unavailable", "Questions are unavailable.")
        try:
            person = body.get("person")
            answer = ask(key, transcript[:500], person if isinstance(person, str) and person else None)
        except KeyError:
            raise api_error(404, "not_found", f"No case {hypothesis_id}.") from None
        except RateLimited as exc:
            headers = {"Retry-After": str(max(1, int(exc.retry_after + 0.999)))} if exc.retry_after else None
            raise api_error(429, "briefing_rate_limited", f"{exc}.", headers) from None
        return JSONResponse({"transcript": transcript, "answer": answer}, headers={"Cache-Control": "no-store"})

"""Task 67: Gradium voice (auditclue.voice; GET /cases/{id}/briefing/audio, GET /voice/alert/{id}, POST /voice/say,
GET /voice/said, POST /cases/{id}/ask/audio). A fake Gradium transport; no socket is opened."""

import json
import shutil
import socket
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from auditclue import voice
from auditclue.api import create_app
from auditclue.config import Settings
from auditclue.voice import (Voice, alert_sentence, amount_words, chunks, date_words, ear_text, number_words,
                             ordinal_words, silent_wav, spoken_facts, wav_seconds)

GOLDEN = Path(__file__).parent / "golden"
UI_TOKEN = "t67-ui-token-0123456789"
AUTH = {"Authorization": f"Bearer {UI_TOKEN}"}
KEY = "gsk_test_SECRET_voice_key_42"


@pytest.fixture(autouse=True)
def no_sockets(monkeypatch, tmp_path):
    def refuse(*a, **k):
        raise AssertionError("a test opened a socket")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path / "data"))  # never the repo's alerts
    monkeypatch.delenv("GRADIUM_API_KEY", raising=False)


class FakeGradium:
    """Answers TTS with a short wav (or an error status) and ASR with NDJSON; records each request."""

    def __init__(self, status=200, fail_times=0, transcript="who changed the bank account"):
        self.requests: list[httpx.Request] = []
        self.status = status
        self.fail_times = fail_times
        self.transcript = transcript

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.fail_times:
            self.fail_times -= 1
            return httpx.Response(500, text="error from server 500: busy")
        if self.status != 200:
            return httpx.Response(self.status, text="nope")
        if request.url.path.endswith("/speech/asr"):
            body = "\n".join(json.dumps(m) for m in ({"type": "text", "text": w, "start_s": 0.1}
                                                     for w in self.transcript.split()))
            return httpx.Response(200, text=body + '\n{"type": "end_text", "stop_s": 1.0}',
                                  headers={"content-type": "application/x-ndjson"})
        return httpx.Response(200, content=silent_wav(0.4, 8000), headers={"content-type": "audio/wav"})

    @property
    def transport(self):
        return httpx.MockTransport(self.handler)

    def bodies(self):
        return [json.loads(r.content) for r in self.requests if r.url.path.endswith("/speech/tts")]


@pytest.fixture
def run_dir(tmp_path):
    target = tmp_path / "run"
    shutil.copytree(GOLDEN, target, ignore=shutil.ignore_patterns("__pycache__", "*.py", "approvals*.jsonl"))
    snap = json.loads((target / "snapshot.json").read_text(encoding="utf-8"))
    snap["alerts"] = [
        {"alert_id": "A-0123456789", "level": "action", "who": "human", "message": "Dana Q. Mockford is ready: review it",
         "resolve": "board", "raised_at": "2025-11-28T10:00:00+00:00",
         "case": {"finding_id": "F-004", "hypothesis_id": "H-021", "person": "Dana Q. Mockford", "amount": 42389.8,
                  "entries": 3}},
        {"alert_id": "A-aaaaaaaaaa", "level": "urgent", "who": "agent", "message": "the loop has not ticked",
         "resolve": "restart", "raised_at": "2025-11-28T10:00:00+00:00"},
    ]
    (target / "snapshot.json").write_text(json.dumps(snap), encoding="utf-8")
    return target


def audio_body(data: bytes, ctype: str = "audio/wav") -> dict:
    import base64

    return {"audio_base64": base64.b64encode(data).decode(), "content_type": ctype}


def client_for(run_dir, fake: FakeGradium | None, key: str | None = KEY, **kw):
    v = Voice(run_dir, key=key or "", transport=fake.transport if fake else None, **kw)
    app = create_app(run_dir, run_dir / "records", run_dir / "documents",
                     Settings(token="org-token-secret", gemini_keys=[], ui_token=UI_TOKEN), briefing_llm=False,
                     voice=v)
    return TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False, headers=AUTH)


# ---------------------------------------------------------------- text for the ear


def test_number_words():
    assert number_words(0) == "zero"
    assert number_words(42389) == "forty-two thousand three hundred eighty-nine"
    assert number_words(1_000_001) == "one million one"
    assert number_words(120) == "one hundred twenty"
    assert [ordinal_words(n) for n in (1, 2, 3, 12, 14, 20, 21, 30, 31)] == [
        "first", "second", "third", "twelfth", "fourteenth", "twentieth", "twenty-first", "thirtieth", "thirty-first"]


def test_amounts_spoken_naturally():
    assert amount_words(42389.80) == "forty-two thousand three hundred eighty-nine dollars eighty"
    assert amount_words(12600) == "twelve thousand six hundred dollars"
    assert amount_words(1) == "one dollar"
    assert amount_words(0.8) == "eighty cents"
    assert amount_words(250.05, "EUR") == "two hundred fifty euros five"
    assert ear_text("paid 42,389.80 USD") == "paid forty-two thousand three hundred eighty-nine dollars eighty"
    assert ear_text("paid USD 1,200.00 and $3.50") == "paid one thousand two hundred dollars and three dollars fifty"
    assert ear_text("Documented 12,600.00 over 3 entries (Jul–Sep 2025)") == \
        "Documented twelve thousand six hundred dollars over three entries (July to September 2025)"
    assert ear_text("a 2.5 ratio, 7 of 12") == "a two point five ratio, seven of twelve"


def test_dates_spoken_naturally():
    assert date_words(2025, 1, 14) == "January fourteenth, twenty twenty-five"
    assert ear_text("on 14 Jan 2025") == "on January fourteenth, twenty twenty-five"
    assert ear_text("on 2025-07-31.") == "on July thirty-first, twenty twenty-five."
    assert ear_text("Sep 3, 2024") == "September third, twenty twenty-four"


def test_ids_and_citations_never_read_out():
    names = {"p-99903": "Casey L. Placeholder"}
    out = ear_text("Casey L. Placeholder (p-99903) keyed entry GJ-2025-0099884 to ACCT-999900007719, as payroll "
                   "register doc-99990000000000000c01 shows [doc-99990000000000000c01]; approved by p-99903 "
                   "for employee no 900017 (F-004, H-021)", names=names)
    assert out == ("Casey L. Placeholder keyed entry ending nine eight eight four to account ending seven seven one "
                   "nine, as payroll register shows; approved by Casey L. Placeholder for employee number ending zero "
                   "zero one seven")
    for raw in ("doc-", "GJ-", "ACCT-", "p-9", "F-004", "H-021", "900017", "[", "]"):
        assert raw not in out, raw
    assert ear_text("keyed by p-12345") == "keyed by another employee"


def test_tags_dropped_and_breaks_between_sections():
    assert ear_text('<b>Hi</b> <break time="3s"/> there') == "Hi there"
    snap = json.loads((GOLDEN / "snapshot.json").read_text(encoding="utf-8"))
    from auditclue.briefing import deterministic

    text = spoken_facts(deterministic(snap, "H-021"))
    assert text.count('<break time="0.6s" />') >= 4 and " <break" in text and "/> " in text
    assert text.startswith("Case briefing. Dana Q. Mockford, Purchasing manager.")
    assert "You are asked to:" in text and "not found in the documents" in text
    for raw in ("doc-", "p-999", "ACCT-", "GJ-"):
        assert raw not in text
    words = voice.words_of(text)
    assert 90 <= words <= 190, words  # 45-70 s at 120-170 words a minute


def test_alert_sentence_for_each_kind():
    case = {"person": "Cyrus C. Halworth", "amount": 42389.8, "entries": 3, "finding_id": "F-001",
            "person_id": "p-1", "hypothesis_id": "H-001"}
    expect = {
        "ready": "Cyrus C. Halworth is ready for your review. Forty-two thousand dollars documented over three "
                 "payments.",
        "authorise": "Cyrus C. Halworth is approved and waits for your authorisation with the SMS code. Forty-two "
                     "thousand dollars documented over three payments.",
        "stale": "Cyrus C. Halworth: the approval is for an earlier text.",
        "unknown_send": "The send to Cyrus C. Halworth has an unknown outcome.",
        "sent": "The accusation of Cyrus C. Halworth was sent.",
        "withdrawn": "The accusation of Cyrus C. Halworth was withdrawn.",
        "candidate": "Cyrus C. Halworth is a strong candidate. Please decide on promotion.",
        "register_hold": "Cyrus C. Halworth is held on an unreadable register.",
        "ingest_stop": "Urgent. Ingest has stopped and needs a setting from you.",
        "stopped": "The loop stopped buying.",
    }
    for kind, start in expect.items():
        level = "urgent" if kind in ("ingest_stop", "unknown_send") else "action"
        s = alert_sentence({"key": f"{kind}:x", "level": level, "who": "human", "message": "m", "case": case})
        assert s.startswith(start), (kind, s)
        assert "F-001" not in s and "p-1" not in s and "H-001" not in s
    acc = alert_sentence({"key": "candidate:H:p", "level": "action", "who": "human",
                          "message": "X is a accomplice candidate: decide", "case": {"person": "X"}})
    assert acc.startswith("X is an accomplice candidate.")
    # no key (the snapshot's mirror): the kind from the message
    assert alert_sentence({"level": "action", "who": "human", "message": "Cyrus is ready: review it",
                           "case": case}).startswith("Cyrus C. Halworth is ready for your review.")
    assert alert_sentence({"level": "info", "who": "human", "message": "something new ACCT-12345678 here"}) \
        == "something new account ending five six seven eight here."


def test_chunks_cut_at_sentences_under_the_limit():
    text = " ".join(f"Sentence number {i} is here." for i in range(200))
    parts = chunks(text, 300)
    assert all(len(p) <= 300 for p in parts) and " ".join(parts) == text
    assert all(p.endswith(".") for p in parts)
    assert chunks("x" * 50, 300) == ["x" * 50]


# ---------------------------------------------------------------- the client


def test_speak_request_shape_and_cache(tmp_path):
    fake = FakeGradium()
    v = Voice(tmp_path, key=KEY, transport=fake.transport)
    data, cached = v.speak("Hello there.", speed=1.25)
    assert not cached and wav_seconds(data) == pytest.approx(0.4)
    req = fake.requests[0]
    assert str(req.url) == "https://api.gradium.ai/api/speech/tts" and req.headers["x-api-key"] == KEY
    body = fake.bodies()[0]
    assert body == {"text": "Hello there.", "voice_id": voice.DEFAULT_VOICE, "output_format": "wav",
                    "only_audio": True, "json_config": json.dumps({"padding_bonus": -1.0})}
    again, cached = v.speak("Hello there.", speed=1.25)
    assert cached and again == data and len(fake.requests) == 1  # a re-listen costs nothing
    assert list((tmp_path / "voice").glob("*.wav"))
    log = (tmp_path / "voice" / "calls.jsonl").read_text()
    assert KEY not in log and "Hello" not in log


def test_long_text_in_chunks_joined(tmp_path):
    fake = FakeGradium()
    v = Voice(tmp_path, key=KEY, transport=fake.transport)
    data, _ = v.speak(" ".join(f"This is sentence {i} of a long briefing." for i in range(80)))
    assert len(fake.requests) >= 2 and all(len(b["text"]) <= voice.CHUNK_CHARS for b in fake.bodies())
    assert wav_seconds(data) == pytest.approx(0.4 * len(fake.requests))


def test_cap_and_retry_and_failures(tmp_path):
    fake = FakeGradium(fail_times=1)
    v = Voice(tmp_path, key=KEY, transport=fake.transport, max_calls=2)
    v.speak("one.")  # first answer 500, the retry succeeds
    assert len(fake.requests) == 2
    v.speak("two.")
    with pytest.raises(voice.VoiceUnavailable, match="2 voice calls"):
        v.speak("three.")
    assert len(fake.requests) == 3
    assert Voice(tmp_path, key=KEY, transport=fake.transport, max_calls=2).calls_used() == 2  # persisted
    with pytest.raises(voice.VoiceUnavailable, match="GRADIUM_API_KEY"):
        Voice(tmp_path / "x", key="").speak("hi.")
    bad = FakeGradium(status=401)
    with pytest.raises(voice.VoiceUnavailable, match="401") as exc:
        Voice(tmp_path / "y", key=KEY, transport=bad.transport).speak("hi.")
    assert KEY not in str(exc.value) and len(bad.requests) == 1  # no retry on a refused key
    assert KEY not in repr(Voice(tmp_path, key=KEY))

    def boom(request):
        raise httpx.ConnectTimeout("slow")

    with pytest.raises(voice.VoiceUnavailable, match="unreachable"):
        Voice(tmp_path / "z", key=KEY, transport=httpx.MockTransport(boom)).speak("hi.")


# ---------------------------------------------------------------- the routes


def test_briefing_audio_route(run_dir):
    fake = FakeGradium()
    c = client_for(run_dir, fake)
    r = c.get("/cases/H-021/briefing/audio?part=facts")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.headers["cache-control"] == "no-store" and r.headers["x-voice-cached"] == "0"
    sent = fake.bodies()[0]["text"]
    assert sent.startswith("Case briefing. Dana Q. Mockford") and "doc-" not in sent
    r2 = c.get("/cases/H-021/briefing/audio?part=facts")
    assert r2.headers["x-voice-cached"] == "1" and len(fake.requests) == 1
    assert c.get("/cases/H-021/briefing/audio?part=ai").json()["error"]["code"] == "no_ai_briefing"
    assert c.get("/cases/H-021/briefing/audio?part=all").status_code == 200  # facts only: no AI yet
    assert c.get("/cases/H-021/briefing/audio?part=nope").status_code == 422
    assert c.get("/cases/H-021/briefing/audio?format=mp3").status_code == 422
    assert c.get("/cases/H-999/briefing/audio").status_code == 404
    assert c.get("/cases/H-021/briefing/audio", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_briefing_audio_reads_a_cached_ai_part(run_dir):
    from auditclue.briefing import Briefer
    from tests.test_briefing import FakeGemini, golden_with_elements

    (run_dir / "snapshot.json").write_text(json.dumps({**golden_with_elements(), "alerts": []}), encoding="utf-8")
    snap = json.loads((run_dir / "snapshot.json").read_text())
    Briefer(run_dir, llm=FakeGemini()).brief(snap, "H-021")  # the drawer generated it before
    fake = FakeGradium()
    c = client_for(run_dir, fake)
    assert c.get("/cases/H-021/briefing/audio?part=ai").status_code == 200
    sent = fake.bodies()[0]["text"]
    assert sent.startswith("AI briefing, not evidence.") and "doc-" not in sent


def test_alert_audio_route(run_dir):
    fake = FakeGradium()
    c = client_for(run_dir, fake)
    r = c.get("/voice/alert/A-0123456789")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert fake.bodies()[0]["text"] == ("Dana Q. Mockford is ready for your review. Forty-two thousand dollars "
                                        "documented over three payments.")
    assert c.get("/voice/alert/A-aaaaaaaaaa").status_code == 404  # the agent's alert is not announced
    assert c.get("/voice/alert/A-ffffffffff").status_code == 404
    assert c.get("/voice/alert/../x").status_code == 404


def test_say_route_rate_limited_and_listed(run_dir):
    fake = FakeGradium()
    clock = {"t": 1000.0}
    v = Voice(run_dir, key=KEY, transport=fake.transport)
    app = create_app(run_dir, run_dir / "records", run_dir / "documents",
                     Settings(token="org-token-secret", gemini_keys=[], ui_token=UI_TOKEN), briefing_llm=False,
                     voice=v, clock=lambda: clock["t"])
    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False, headers=AUTH)
    r = c.post("/voice/say", json={"text": "A human decision is needed on case GJ-2025-0090884."})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert fake.bodies()[0]["text"] == "A human decision is needed on case entry ending zero eight eight four."
    r = c.post("/voice/say", json={"text": "Something else."})
    assert r.status_code == 429 and r.json()["error"]["code"] == "voice_rate_limited" and r.headers["retry-after"]
    clock["t"] += 5
    assert c.post("/voice/say", json={"text": "Something else."}).status_code == 200
    said = c.get("/voice/said").json()["said"]
    assert [s["text"] for s in said] == ["A human decision is needed on case GJ-2025-0090884.", "Something else."]
    # a replay of a line (the board's announcer) is a cache hit: no rate limit, no new line
    assert c.post("/voice/say", json={"text": "Something else.", "replay": True}).status_code == 200
    assert len(c.get("/voice/said").json()["said"]) == 2 and len(fake.requests) == 2
    assert c.post("/voice/say", json={"text": "x" * 401}).status_code == 422
    assert c.post("/voice/say", json={"text": ""}).status_code == 422
    assert c.post("/voice/say", json={"text": "hi"}, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_voice_unavailable_is_503_never_a_crash(run_dir):
    c = client_for(run_dir, None, key="")
    for r in (c.get("/cases/H-021/briefing/audio"), c.get("/voice/alert/A-0123456789"),
              c.post("/voice/say", json={"text": "hello"})):
        assert r.status_code == 503 and r.json()["error"]["code"] == "voice_unavailable"
        assert "GRADIUM_API_KEY" in r.json()["error"]["message"]
    c = client_for(run_dir, FakeGradium(status=500))
    r = c.get("/cases/H-021/briefing/audio")
    assert r.status_code == 503 and r.json()["error"]["code"] == "voice_unavailable"
    assert c.get("/voice/said").json() == {"said": [], "available": True}


def test_ask_audio_transcribes_then_asks(run_dir):
    fake = FakeGradium(transcript="who changed the bank account")
    c = client_for(run_dir, fake)
    r = c.post("/cases/H-021/ask/audio", json=audio_body(silent_wav(0.2)))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["transcript"] == "who changed the bank account"
    assert body["answer"]["question"] == "who changed the bank account"
    asr = fake.requests[0]
    assert asr.url.path == "/api/speech/asr" and json.loads(asr.url.params["json_config"]) == {"language": "en"}
    assert c.post("/cases/H-021/ask/audio", json=audio_body(b"x", "audio/webm")).status_code == 415
    assert c.post("/cases/H-021/ask/audio", json=audio_body(b"")).status_code == 422
    assert c.post("/cases/H-021/ask/audio", json={"audio_base64": "!!"}).status_code == 422
    assert c.post("/cases/H-021/ask/audio", content=silent_wav(0.1),
                  headers={"content-type": "audio/wav"}).status_code == 403  # every POST is JSON


def test_no_secret_in_any_response(run_dir):
    fake = FakeGradium()
    c = client_for(run_dir, fake)
    responses = [c.get("/cases/H-021/briefing/audio"), c.get("/voice/alert/A-0123456789"),
                 c.post("/voice/say", json={"text": "hello"}), c.get("/voice/said"),
                 c.post("/cases/H-021/ask/audio", json=audio_body(silent_wav(0.1)))]
    bad = client_for(run_dir, FakeGradium(status=500))
    responses.append(bad.post("/voice/say", json={"text": "another line"}))
    for r in responses:
        assert KEY.encode() not in r.content and KEY not in json.dumps(dict(r.headers))
    for path in (run_dir / "voice").iterdir():
        assert KEY.encode() not in path.read_bytes()


# ---------------------------------------------------------------- review gemreview4 (agent_surface)

_W = {w: i for i, w in enumerate(["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                                  "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen",
                                  "eighteen", "nineteen"])}
_W |= {w: 10 * i for i, w in enumerate(["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty",
                                        "ninety"]) if w}
_SC = {"thousand": 10**3, "million": 10**6, "billion": 10**9}


def _words_value(words: list[str]) -> int:
    total = current = 0
    for w in words:
        for part in w.split("-"):
            if part in _W:
                current += _W[part]
            elif part == "hundred":
                current *= 100
            elif part in _SC:
                total += current * _SC[part]
                current = 0
            else:
                raise ValueError(part)
    return total + current


def spoken_value(text: str) -> float:
    """The number a spoken amount or count denotes ("forty-two thousand ... dollars eighty" -> 42389.80)."""
    words = text.replace(",", " ").split()
    unit = next((i for i, w in enumerate(words) if w in ("dollars", "dollar", "point")), None)
    if unit is None:
        return float(_words_value(words))
    whole = _words_value(words[:unit])
    rest = words[unit + 1:]
    if words[unit] == "point":
        return float(f"{whole}." + "".join(str(_W[w]) for w in rest))
    return whole + (_words_value(rest) / 100 if rest else 0)


AMOUNTS = ["1,695.40", "3,209.41", "42,389.80", "898.33", "25.22", "96.58", "71.36", "300000.00", "137,508.07",
           "1,225.54", "42389.80"]
COUNTS = ["108,000", "108000", "84", "28"]


@pytest.mark.parametrize("written", AMOUNTS)
@pytest.mark.parametrize("form", ["{} USD", "USD {}", "${}", "{}"])
def test_spoken_amount_denotes_exactly_the_written_number(written, form):
    spoken = ear_text("Documented " + form.format(written) + " in all.")
    middle = spoken.removeprefix("Documented ").removesuffix(" in all.")
    assert spoken_value(middle) == pytest.approx(float(written.replace(",", ""))), spoken
    assert not any(c.isdigit() for c in spoken), spoken


@pytest.mark.parametrize("written", AMOUNTS)
def test_spoken_amount_without_a_currency_label(written):
    spoken = ear_text(f"Documented {written} over 3 entries", currency="")
    middle = spoken.removeprefix("Documented ").removesuffix(" over three entries")
    assert spoken_value(middle) == pytest.approx(float(written.replace(",", ""))), spoken


@pytest.mark.parametrize("written", COUNTS)
def test_spoken_counts_denote_the_number(written):
    spoken = ear_text(f"read {written} lines")
    assert spoken_value(spoken.removeprefix("read ").removesuffix(" lines")) == int(written.replace(",", "")), spoken


def test_amounts_next_to_ids_and_dates_survive():
    out = ear_text("42389.80 USD paid on 2025-01-14 by p-00326 to ACCT-314404213645 (GJ-2025-0099201); 300000.00 "
                   "documented", names={"p-00326": "Cyrus C. Halworth"})
    assert out == ("forty-two thousand three hundred eighty-nine dollars eighty paid on January fourteenth, twenty "
                   "twenty-five by Cyrus C. Halworth to account ending three six four five (entry ending nine two "
                   "zero one); three hundred thousand dollars documented")


@pytest.mark.parametrize("bad", ["2025-13-45", "2025-02-00", "2025-00-10", "31 Foo 2025", "45 Jan 2025"])
def test_invalid_dates_fall_back_to_the_text(bad):
    out = ear_text(f"on {bad} it was")  # never raises
    assert out.startswith("on ") and out.endswith(" it was")
    if bad.startswith("2025-"):
        assert bad in out


def test_say_uses_the_dataset_currency_and_limits_every_announced_line(run_dir):
    snap = json.loads((run_dir / "snapshot.json").read_text())
    snap["labels"]["currency"] = "EUR"
    (run_dir / "snapshot.json").write_text(json.dumps(snap))
    fake = FakeGradium()
    clock = {"t": 1000.0}
    v = Voice(run_dir, key=KEY, transport=fake.transport)
    app = create_app(run_dir, run_dir / "records", run_dir / "documents",
                     Settings(token="org-token-secret", gemini_keys=[], ui_token=UI_TOKEN), briefing_llm=False,
                     voice=v, clock=lambda: clock["t"])
    c = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False, headers=AUTH)
    assert c.post("/voice/say", json={"text": "Paid 42,389.80 EUR."}).status_code == 200
    assert fake.bodies()[0]["text"] == "Paid forty-two thousand three hundred eighty-nine euros eighty."
    # the same (cached) line again as a new announcement: limited like a new one, not appended to said.jsonl
    r = c.post("/voice/say", json={"text": "Paid 42,389.80 EUR."})
    assert r.status_code == 429 and len(c.get("/voice/said").json()["said"]) == 1
    assert c.post("/voice/say", json={"text": "Paid 42,389.80 EUR.", "replay": True}).status_code == 200


def test_failed_calls_are_refunded_and_a_failure_pauses_gradium(tmp_path):
    clock = {"t": 0.0}
    fake = FakeGradium(status=500)
    v = Voice(tmp_path, key=KEY, transport=fake.transport, max_calls=3, clock=lambda: clock["t"])
    with pytest.raises(voice.VoiceUnavailable):
        v.speak("one.")
    assert v.calls_used() == 0
    n = len(fake.requests)
    with pytest.raises(voice.VoiceUnavailable, match="failed just now"):
        v.speak("two.")
    assert len(fake.requests) == n  # no call during the pause
    clock["t"] += voice.FAIL_PAUSE_S + 1
    fake.status = 200
    v.speak("two.")
    assert v.calls_used() == 1


def test_a_read_timeout_is_not_retried(tmp_path):
    seen = []

    def slow(request):
        seen.append(request)
        raise httpx.ReadTimeout("slow")

    with pytest.raises(voice.VoiceUnavailable, match="did not answer"):
        Voice(tmp_path, key=KEY, transport=httpx.MockTransport(slow)).speak("hi.")
    assert len(seen) == 1


def test_ask_audio_passes_the_person(run_dir, monkeypatch):
    fake = FakeGradium(transcript="who keyed it")
    c = client_for(run_dir, fake)
    r = c.post("/cases/H-021/ask/audio", json={**audio_body(silent_wav(0.1)), "person": "p-99901"})
    assert r.status_code == 200 and r.json()["answer"]["person_id"] == "p-99901"


def test_key_never_in_a_log_line_or_the_mcp_scrub(run_dir, caplog, monkeypatch, tmp_path):
    import logging

    caplog.set_level(logging.DEBUG)
    c = client_for(run_dir, FakeGradium(status=500))
    c.get("/cases/H-021/briefing/audio")
    c2 = client_for(run_dir, FakeGradium())
    c2.get("/voice/alert/A-0123456789")
    assert KEY not in caplog.text
    from auditclue.mcp_server import Ops

    monkeypatch.setenv("GRADIUM_API_KEY", KEY)
    env = tmp_path / ".env"
    env.write_text("")
    assert Ops(workdir=tmp_path, env_file=env).scrub(f"x {KEY} y") == "x [secret] y"

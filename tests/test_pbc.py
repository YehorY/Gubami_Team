import hashlib
import json

import httpx
import pytest

from auditclue import pbc as pbc_module
from auditclue.config import Settings
from auditclue.pbc import FinalNotAllowed, PbcError, PbcGateway, UnitCapExceeded, UnknownTransaction

TOKEN = "secret-test-token"
SETTINGS = Settings(token=TOKEN, gemini_keys=[], base_url="https://pbc.test")


def file_bytes(document_id: str) -> bytes:
    return f"content of {document_id}".encode()


def doc_json(dataset: str, document_id: str, filename: str) -> dict:
    return {
        "document_id": document_id,
        "filename": filename,
        "content_type": "application/pdf",
        "bytes": len(file_bytes(document_id)),
        "sha256": hashlib.sha256(file_bytes(document_id)).hexdigest(),
        "download_path": f"/api/{dataset}/documents/{document_id}",
    }


def ready(dataset: str, ids: list[str], documents: list[dict], unavailable: list[dict] | None = None) -> dict:
    return {
        "request_id": "r-1",
        "dataset": dataset,
        "dataset_version": "v1",
        "status": "ready",
        "resolved_scope": {"sources": [], "transaction_ids": ids},
        "documents": documents,
        "unavailable": unavailable or [],
        "usage": {},
        "metered": {"transaction_units": len(ids), "question_documents": 0},
    }


class FakeApi:
    """Records every call; `pbc` maps a request body's IDs to a response (or callable)."""

    def __init__(self, dataset: str = "practice", docs_per_id: int = 2):
        self.dataset = dataset
        self.docs_per_id = docs_per_id
        self.calls: list[httpx.Request] = []
        self.pbc_responses: list = []  # optional queue of overrides
        self.server_units = 0  # the team's running total: reported by GET /usage and in each served answer
        self.usage_override: dict | None = None

    def pbc_calls(self) -> list[list[str]]:
        return [json.loads(r.content)["transaction_ids"] for r in self.calls if r.url.path.endswith("/pbc")]

    def default_pbc(self, ids: list[str]) -> httpx.Response:
        docs = [doc_json(self.dataset, f"d-{i}-{n}", f"invoice {n}.pdf") for i in ids for n in range(self.docs_per_id)]
        self.server_units += len(ids)
        body = ready(self.dataset, ids, docs)
        body["usage"] = self.usage()
        return httpx.Response(200, json=body)

    def usage(self) -> dict:
        units = self.server_units
        return {
            "requests": 1, "unique_transaction_ids": units, "source_requests": 0, "bytes_downloaded": 0,
            "transaction_units": units, "question_documents": 0, "metered_units": units,
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.url.path.endswith("/usage"):
            return httpx.Response(200, json=self.usage_override if self.usage_override is not None else self.usage())
        if request.url.path.endswith("/pbc"):
            ids = json.loads(request.content)["transaction_ids"]
            if self.pbc_responses:
                override = self.pbc_responses.pop(0)
                return override(ids) if callable(override) else override
            return self.default_pbc(ids)
        document_id = request.url.path.rsplit("/", 1)[1]
        body = file_bytes(document_id)
        return httpx.Response(200, content=body, headers={"X-Content-SHA256": hashlib.sha256(body).hexdigest()})


SLEEPS: list[float] = []


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    SLEEPS.clear()
    monkeypatch.setattr("auditclue.pbc.time.sleep", SLEEPS.append)
    return tmp_path


def gateway(api: FakeApi, dataset: str = "practice", **kwargs) -> PbcGateway:
    kwargs.setdefault("unit_cap", 10)
    return PbcGateway(dataset, SETTINGS, transport=httpx.MockTransport(api), **kwargs)


def test_request_downloads_and_caches(data_dir):
    api = FakeApi()
    gw = gateway(api)

    docs = gw.request(["GJ-1"])

    assert len(docs) == 2
    for doc in docs:
        assert doc.entry_ids == ["GJ-1"]
        assert doc.path.parent == data_dir / "practice" / "documents"
        assert doc.path.name == f"{doc.document_id}__{doc.filename}"
        assert doc.path.read_bytes() == file_bytes(doc.document_id)
        assert doc.sha256 == hashlib.sha256(file_bytes(doc.document_id)).hexdigest()
    assert gw.units_used() == 1
    assert gw.held("GJ-1")
    [line] = gw.log()
    assert line["entry_ids"] == ["GJ-1"] and line["units"] == 1
    assert all("download_path" in d for d in line["documents"])
    assert TOKEN not in (data_dir / "practice" / "state" / "pbc.jsonl").read_text()


def test_held_id_is_never_sent_again():
    api = FakeApi()
    gw = gateway(api)
    first = gw.request(["GJ-1"])
    api.calls.clear()

    again = gw.request(["GJ-1"])

    assert api.calls == []
    assert again == first
    assert gw.units_used() == 1


def test_mixed_request_sends_only_new_ids_one_per_call():
    api = FakeApi()
    gw = gateway(api)
    gw.request(["GJ-1"])

    docs = gw.request(["GJ-1", "GJ-2", "GJ-3", "GJ-2"])

    assert api.pbc_calls() == [["GJ-1"], ["GJ-2"], ["GJ-3"]]
    assert {d.entry_ids[0] for d in docs} == {"GJ-1", "GJ-2", "GJ-3"}
    assert len(docs) == 6
    assert gw.units_used() == 3


def test_unit_cap_blocks_before_sending():
    api = FakeApi()
    gw = gateway(api, unit_cap=1)

    with pytest.raises(UnitCapExceeded):
        gw.request(["GJ-1", "GJ-2"])

    assert api.calls == []
    assert gw.units_used() == 0


def test_dry_run_sends_nothing(data_dir):
    api = FakeApi()
    gw = gateway(api, dry_run=True)

    assert gw.request(["GJ-1"]) == []

    assert api.calls == []
    assert not gw.held("GJ-1")
    assert gw.units_used() == 0
    assert gw.log() == []


def test_final_requires_allow_final():
    api = FakeApi(dataset="final")
    gw = gateway(api, dataset="final")

    with pytest.raises(FinalNotAllowed):
        gw.request(["GJ-1"])
    assert api.calls == []

    allowed = gateway(api, dataset="final", allow_final=True)
    assert len(allowed.request(["GJ-1"])) == 2


def test_too_broad_splits_batch():
    api = FakeApi()
    too_broad = httpx.Response(
        422,
        json={"code": "CLARIFICATION_REQUIRED", "reason": "too_broad", "message": "send fewer IDs", "retryable": False},
    )
    api.pbc_responses = [too_broad]
    gw = gateway(api)

    docs = gw.request(["GJ-1", "GJ-2", "GJ-3", "GJ-4"], batch=True)

    assert api.pbc_calls() == [["GJ-1", "GJ-2", "GJ-3", "GJ-4"], ["GJ-1", "GJ-2"], ["GJ-3", "GJ-4"]]
    assert len(docs) == 8
    assert gw.units_used() == 4
    assert [line["entry_ids"] for line in gw.log()] == [["GJ-1", "GJ-2"], ["GJ-3", "GJ-4"]]


def test_unavailable_marks_held():
    api = FakeApi()
    unavailable = [{"reference": "INV-1 delivery note", "status": "unavailable", "reason": "not retained"}]
    api.pbc_responses = [lambda ids: httpx.Response(200, json=ready("practice", ids, [], unavailable))]
    gw = gateway(api)

    assert gw.request(["GJ-1"]) == []

    assert gw.held("GJ-1")
    assert gw.documents_for("GJ-1") == []
    assert gw.log()[0]["unavailable"] == unavailable
    assert gw.units_used() == 1


def test_no_evidence_marks_held_with_no_documents_and_is_free():
    api = FakeApi()
    api.pbc_responses = [
        httpx.Response(
            422,
            json={"code": "CLARIFICATION_REQUIRED", "reason": "no_evidence", "message": "none", "retryable": False},
        )
    ]
    gw = gateway(api)

    assert gw.request(["GJ-1"]) == []

    assert gw.held("GJ-1")
    assert gw.units_used() == 0
    api.calls.clear()
    gw.request(["GJ-1"])
    assert api.calls == []


def test_unknown_transaction_raises_and_does_not_mark_held():
    api = FakeApi()
    api.pbc_responses = [
        httpx.Response(422, json={"code": "UNKNOWN_TRANSACTION", "message": "not in ledger", "retryable": False})
    ]
    gw = gateway(api)

    with pytest.raises(UnknownTransaction, match="JEL-9"):
        gw.request(["JEL-9"])

    assert not gw.held("JEL-9")
    assert gw.log() == []


def test_retry_reuses_idempotency_key_after_5xx_and_429():
    api = FakeApi()
    api.pbc_responses = [
        httpx.Response(503, json={"code": "STORAGE", "message": "retry", "retryable": True}, headers={"Retry-After": "1"}),
        httpx.Response(429, json={"code": "LIMIT", "message": "slow", "retryable": True}, headers={"Retry-After": "2"}),
    ]
    gw = gateway(api)

    assert len(gw.request(["GJ-1"])) == 2

    keys = [r.headers["Idempotency-Key"] for r in api.calls if r.url.path.endswith("/pbc")]
    assert len(keys) == 3 and len(set(keys)) == 1
    assert gw.units_used() == 1


def test_other_client_error_raises_without_marking_held():
    api = FakeApi()
    api.pbc_responses = [httpx.Response(401, json={"code": "UNAUTHORIZED", "message": "bad", "retryable": False})]
    gw = gateway(api)

    with pytest.raises(PbcError) as excinfo:
        gw.request(["GJ-1"])

    assert TOKEN not in str(excinfo.value)
    assert not gw.held("GJ-1")


def test_restart_is_consistent():
    api = FakeApi()
    gateway(api).request(["GJ-1", "GJ-2"])

    reborn = gateway(api)

    assert reborn.units_used() == 2
    assert reborn.held("GJ-1") and reborn.held("GJ-2") and not reborn.held("GJ-3")


def test_crash_before_download_refetches_documents_for_free():
    api = FakeApi()
    gw = gateway(api)
    docs = gw.request(["GJ-1"])
    for doc in docs:
        doc.path.unlink()  # as if the process died after writing the log line
    api.calls.clear()

    again = gateway(api).documents_for("GJ-1")

    assert api.pbc_calls() == []
    assert len(api.calls) == 2  # two free downloads
    assert all(doc.path.read_bytes() == file_bytes(doc.document_id) for doc in again)


def test_checksum_mismatch_raises():
    api = FakeApi()
    real = api.__call__

    def corrupt(request):
        response = real(request)
        if "/documents/" in request.url.path:
            return httpx.Response(
                200, content=b"garbage", headers={"X-Content-SHA256": response.headers["X-Content-SHA256"]}
            )
        return response

    gw = PbcGateway("practice", SETTINGS, unit_cap=10, transport=httpx.MockTransport(corrupt))

    with pytest.raises(PbcError, match="checksum"):
        gw.request(["GJ-1"])
    assert gw.held("GJ-1")  # the log was written first; download can be retried for free


def test_cli_prints_paths_and_units(monkeypatch, capsys, data_dir):
    import functools

    from auditclue import run

    api = FakeApi()
    monkeypatch.setattr(run, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(run, "PbcGateway", functools.partial(PbcGateway, transport=httpx.MockTransport(api)))

    run.main(["pbc", "practice", "GJ-1", "--unit-cap", "1"])

    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "units 1"
    assert len(out) == 3 and all(str(data_dir / "practice" / "documents") in line for line in out[:2])
    assert TOKEN not in "\n".join(out)

    run.main(["pbc", "practice", "GJ-1", "GJ-2", "--unit-cap", "2", "--dry-run"])
    out = capsys.readouterr().out.splitlines()
    assert "GJ-2 would request" in out and out[-1] == "units 1"


# --- fix round 1 -------------------------------------------------------------------------------


def retryable(status: int, retry_after: str | None = None) -> httpx.Response:
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return httpx.Response(status, json={"code": "BUSY", "message": "later", "retryable": True}, headers=headers)


def pbc_keys(api: FakeApi) -> list[str]:
    return [r.headers["Idempotency-Key"] for r in api.calls if r.url.path.endswith("/pbc")]


def state_file(data_dir, name: str) -> str:
    path = data_dir / "practice" / "state" / name
    return path.read_text() if path.exists() else ""


def test_kill_after_post_before_log_replays_same_key(data_dir, monkeypatch):
    api = FakeApi()
    gw = gateway(api)

    def killed(entry):
        raise KeyboardInterrupt("killed after the server served the POST")

    monkeypatch.setattr(gw, "_append_log", killed)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-1"])
    assert "GJ-1" in state_file(data_dir, "pbc.pending.jsonl")
    assert TOKEN not in state_file(data_dir, "pbc.pending.jsonl")

    reborn = gateway(api)
    assert len(reborn.request(["GJ-1"])) == 2

    keys = pbc_keys(api)
    assert len(keys) == 2 and keys[0] == keys[1]
    assert api.pbc_calls() == [["GJ-1"], ["GJ-1"]]
    assert reborn.units_used() == 1 and reborn.held("GJ-1")
    assert len(reborn.log()) == 1
    api.calls.clear()
    gateway(api).request(["GJ-1"])
    assert api.calls == []


def test_pending_intent_is_replayed_before_anything_new(monkeypatch):
    api = FakeApi()
    gw = gateway(api)
    monkeypatch.setattr(gw, "_append_log", lambda entry: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-1"])

    gateway(api).request(["GJ-2"])

    assert api.pbc_calls() == [["GJ-1"], ["GJ-1"], ["GJ-2"]]
    keys = pbc_keys(api)
    assert keys[0] == keys[1] != keys[2]


def test_retries_exhausted_then_restart_reuses_key(data_dir):
    api = FakeApi()
    api.pbc_responses = [retryable(503, "1")] * 5
    gw = gateway(api)

    with pytest.raises(PbcError):
        gw.request(["GJ-1"])
    assert not gw.held("GJ-1")

    reborn = gateway(api)
    assert len(reborn.request(["GJ-1"])) == 2
    keys = pbc_keys(api)
    assert len(keys) == 6 and len(set(keys)) == 1
    assert reborn.units_used() == 1


def test_transport_timeout_is_retried_with_same_key():
    api = FakeApi()
    timeouts = [httpx.ReadTimeout("slow"), httpx.ConnectError("down")]

    def flaky(ids):
        raise timeouts.pop(0)

    api.pbc_responses = [flaky, flaky]
    gw = gateway(api)

    assert len(gw.request(["GJ-1"])) == 2
    keys = pbc_keys(api)
    assert len(keys) == 3 and len(set(keys)) == 1
    assert SLEEPS == [2, 4]


def test_5xx_on_final_attempt_raises_and_keeps_pending(data_dir):
    api = FakeApi()
    api.pbc_responses = [retryable(500)] * 5
    gw = gateway(api, unit_cap=1)

    with pytest.raises(PbcError, match="HTTP 500"):
        gw.request(["GJ-1"])

    assert len(pbc_keys(api)) == 5
    assert "GJ-1" in state_file(data_dir, "pbc.pending.jsonl")
    with pytest.raises(UnitCapExceeded):  # the pending ID counts as spent
        gateway(api, unit_cap=1).request(["GJ-2"])


def test_retry_after_is_honoured_and_capped():
    api = FakeApi()
    api.pbc_responses = [retryable(503, "1"), retryable(429, "7"), retryable(503, "600"), retryable(502)]
    gw = gateway(api)

    gw.request(["GJ-1"])

    assert SLEEPS == [1.0, 7.0, 60.0, 16.0]
    assert len(set(pbc_keys(api))) == 1


def test_409_with_retry_after_is_retried_with_same_key():
    api = FakeApi()
    api.pbc_responses = [retryable(409, "3")]
    gw = gateway(api)

    assert len(gw.request(["GJ-1"])) == 2
    keys = pbc_keys(api)
    assert len(keys) == 2 and keys[0] == keys[1]
    assert SLEEPS == [3.0]


def test_malformed_200_keeps_pending_intent(data_dir):
    api = FakeApi()
    api.pbc_responses = [httpx.Response(200, content=b"<html>proxy page</html>")]
    gw = gateway(api)

    with pytest.raises(PbcError):
        gw.request(["GJ-1"])
    assert not gw.held("GJ-1")
    assert "GJ-1" in state_file(data_dir, "pbc.pending.jsonl")

    assert len(gateway(api).request(["GJ-1"])) == 2
    keys = pbc_keys(api)
    assert keys[0] == keys[1]


def test_definitive_rejection_clears_pending_intent():
    api = FakeApi()
    api.pbc_responses = [
        httpx.Response(422, json={"code": "UNKNOWN_TRANSACTION", "message": "not in ledger", "retryable": False})
    ]
    gw = gateway(api, unit_cap=1)
    with pytest.raises(UnknownTransaction):
        gw.request(["JEL-9"])

    gateway(api, unit_cap=1).request(["GJ-1"])  # the rejected ID is free and no longer pending

    assert api.pbc_calls() == [["JEL-9"], ["GJ-1"]]


def test_torn_log_tail_is_terminated_and_recovered(data_dir, monkeypatch):
    api = FakeApi()
    gateway(api).request(["GJ-A"])
    gw = gateway(api)
    real_append = gw._append_log

    def torn(entry):
        line = json.dumps(entry)
        with (data_dir / "practice" / "state" / "pbc.jsonl").open("a") as handle:
            handle.write(line[: len(line) // 2])
        raise KeyboardInterrupt("power cut mid-write")

    monkeypatch.setattr(gw, "_append_log", torn)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-C"])
    del real_append

    reborn = gateway(api)
    assert reborn.units_used() == 1 and not reborn.held("GJ-C")
    reborn.request(["GJ-C"])
    keys = pbc_keys(api)
    assert keys[-1] == keys[-2]  # replayed with the same key

    again = gateway(api)
    assert again.units_used() == 2
    assert again.held("GJ-A") and again.held("GJ-C")
    api.calls.clear()
    again.request(["GJ-C", "GJ-D"])
    assert api.pbc_calls() == [["GJ-D"]]
    assert gateway(api).units_used() == 3
    text = state_file(data_dir, "pbc.jsonl")
    assert text.endswith("\n") and len(text.splitlines()) == 4  # A, fragment kept, C, D


def test_torn_line_without_pending_intent_refuses_to_send(data_dir):
    api = FakeApi()
    gateway(api).request(["GJ-A"])
    with (data_dir / "practice" / "state" / "pbc.jsonl").open("a") as handle:
        handle.write('{"entry_ids": ["GJ-X"], "idem')

    gw = gateway(api)
    assert gw.units_used() == 1 and gw.held("GJ-A")
    api.calls.clear()
    with pytest.raises(PbcError, match="pbc.jsonl"):
        gw.request(["GJ-B"])
    assert api.calls == []


def test_unit_cap_is_a_lifetime_ceiling_across_instances():
    api = FakeApi()
    gateway(api, unit_cap=1).request(["GJ-1"])

    with pytest.raises(UnitCapExceeded):
        gateway(api, unit_cap=1).request(["GJ-2"])

    assert api.pbc_calls() == [["GJ-1"]]
    gateway(api, unit_cap=2).request(["GJ-2"])
    assert api.pbc_calls() == [["GJ-1"], ["GJ-2"]]


def test_dry_run_counts_would_send_against_cap():
    api = FakeApi()
    gw = gateway(api, unit_cap=2, dry_run=True)
    gw.request(["GJ-1"])
    gw.request(["GJ-1", "GJ-2"])

    with pytest.raises(UnitCapExceeded):
        gw.request(["GJ-3"])
    assert gw.would_send == ["GJ-1", "GJ-2"]
    assert api.calls == []


def test_second_instance_rereads_log_before_sending():
    api = FakeApi()
    first, second = gateway(api), gateway(api)  # both loaded an empty log

    first.request(["GJ-1"])
    api.calls.clear()
    docs = second.request(["GJ-1"])

    assert api.calls == []
    assert len(docs) == 2 and second.units_used() == 1


def test_download_path_outside_dataset_is_refused():
    api = FakeApi()
    evil = doc_json("practice", "d-1", "x.pdf")
    evil["download_path"] = "https://evil.test/api/practice/documents/d-1"
    sneaky = doc_json("practice", "d-2", "y.pdf")
    sneaky["download_path"] = "/api/practice/documents/../usage"
    for bad in (evil, sneaky):
        api.pbc_responses = [lambda ids, bad=bad: httpx.Response(200, json=ready("practice", ids, [bad]))]
        gw = gateway(api)
        api.calls.clear()
        with pytest.raises(PbcError, match="download_path"):
            gw.request([f"GJ-{bad['document_id']}"])
        assert [r.url.path for r in api.calls] == ["/api/practice/pbc"]


def test_document_id_is_sanitised_in_file_path(data_dir):
    api = FakeApi()
    hostile = doc_json("practice", "d-9", "../../evil.pdf")
    hostile["document_id"] = "../../../outside"
    hostile["download_path"] = "/api/practice/documents/d-9"
    api.pbc_responses = [lambda ids: httpx.Response(200, json=ready("practice", ids, [hostile]))]

    [doc] = gateway(api).request(["GJ-1"])

    assert doc.path.parent == data_dir / "practice" / "documents"
    assert doc.path.exists()


def test_cli_errors_exit_nonzero_without_traceback(monkeypatch, capsys):
    import functools

    from auditclue import run

    api = FakeApi()
    monkeypatch.setattr(run, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(run, "PbcGateway", functools.partial(PbcGateway, transport=httpx.MockTransport(api)))

    with pytest.raises(SystemExit) as excinfo:
        run.main(["pbc", "practice", "GJ-1", "GJ-2", "--unit-cap", "1"])

    assert excinfo.value.code not in (0, None)
    err = capsys.readouterr().err
    assert "unit cap" in err.lower() and "Traceback" not in err
    assert api.calls == []


# --- fix round 2 -------------------------------------------------------------------------------


def unauthorized() -> httpx.Response:
    return httpx.Response(401, json={"code": "UNAUTHORIZED", "message": "expired", "retryable": False})


def kill_append(monkeypatch, gw: PbcGateway) -> None:
    def killed(entry):
        raise KeyboardInterrupt("killed after the server served the POST")

    monkeypatch.setattr(gw, "_append_log", killed)


def test_ambiguous_intent_then_401_on_replay_stays_open(data_dir):
    api = FakeApi()
    api.pbc_responses = [retryable(503)] * 5 + [unauthorized()]
    with pytest.raises(PbcError):
        gateway(api).request(["GJ-1"])

    with pytest.raises(PbcError, match="401"):
        gateway(api).request(["GJ-1"])  # the replay is refused; the outcome of the 503s is still unknown

    assert "rejected" not in state_file(data_dir, "pbc.pending.jsonl")
    reborn = gateway(api)
    assert len(reborn.request(["GJ-1"])) == 2
    keys = pbc_keys(api)
    assert len(keys) == 7 and len(set(keys)) == 1
    assert reborn.units_used() == 1


@pytest.mark.parametrize(
    "refusal",
    [
        unauthorized(),
        httpx.Response(403, json={"code": "TEAM_DISABLED", "message": "no", "retryable": False}),
        httpx.Response(409, content=b"conflict"),
        httpx.Response(400, json={"code": "BAD_REQUEST", "message": "bad body", "retryable": False}),
        httpx.Response(404, json={"code": "NOT_FOUND", "message": "gone", "retryable": False}),
        httpx.Response(408, content=b"timeout at proxy"),
        httpx.Response(409, json={"code": "CONFLICT", "message": "payload conflict", "retryable": False}),
    ],
)
def test_retry_then_4xx_in_same_call_keeps_intent_open(refusal):
    api = FakeApi()
    api.pbc_responses = [retryable(503), refusal]
    with pytest.raises(PbcError):
        gateway(api).request(["GJ-1"])

    gateway(api).request(["GJ-1"])

    keys = pbc_keys(api)
    assert len(keys) == 3 and len(set(keys)) == 1


def test_killed_intent_then_401_on_replay_stays_open(monkeypatch):
    api = FakeApi()
    gw = gateway(api)
    kill_append(monkeypatch, gw)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-1"])
    api.pbc_responses = [unauthorized()]
    with pytest.raises(PbcError):
        gateway(api).request(["GJ-1"])

    gateway(api).request(["GJ-1"])

    assert len(set(pbc_keys(api))) == 1


def test_unknown_transaction_on_replay_is_definitive(data_dir):
    api = FakeApi()
    api.pbc_responses = [retryable(503)] * 5 + [
        httpx.Response(422, json={"code": "UNKNOWN_TRANSACTION", "message": "not in ledger", "retryable": False})
    ]
    with pytest.raises(PbcError):
        gateway(api).request(["JEL-9"])
    with pytest.raises(UnknownTransaction):
        gateway(api, unit_cap=1).request(["JEL-9"])

    gateway(api, unit_cap=1).request(["GJ-1"])
    assert api.pbc_calls()[-1] == ["GJ-1"]


def test_crash_while_recording_torn_line_still_recovers(data_dir, monkeypatch):
    api = FakeApi()
    gw = gateway(api)

    def torn(entry):
        line = json.dumps(entry)
        with (data_dir / "practice" / "state" / "pbc.jsonl").open("a") as handle:
            handle.write(line[: len(line) // 2])
        raise KeyboardInterrupt("power cut mid-write")

    monkeypatch.setattr(gw, "_append_log", torn)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-C"])

    real = pbc_module._append_line

    def crash_on_torn_record(path, record):
        if record.get("op") == "torn":
            raise KeyboardInterrupt("power cut while repairing")
        real(path, record)

    monkeypatch.setattr(pbc_module, "_append_line", crash_on_torn_record)
    with pytest.raises(KeyboardInterrupt):
        gateway(api).request(["GJ-C"])
    monkeypatch.setattr(pbc_module, "_append_line", real)

    reborn = gateway(api)
    reborn.request(["GJ-C"])
    assert reborn.held("GJ-C") and gateway(api).units_used() == 1


def test_crash_after_torn_record_before_newline_still_recovers(data_dir, monkeypatch):
    api = FakeApi()
    gw = gateway(api)
    kill_append(monkeypatch, gw)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-C"])
    with (data_dir / "practice" / "state" / "pbc.jsonl").open("a") as handle:
        handle.write('{"idem')  # torn before the key: reconciled via the single open intent

    middle = gateway(api)
    monkeypatch.setattr(middle, "_terminate_log_tail", lambda: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        middle.request(["GJ-C"])

    reborn = gateway(api)
    reborn.request(["GJ-C"])
    again = gateway(api)
    assert again.held("GJ-C") and again.units_used() == 1
    api.calls.clear()
    again.request(["GJ-D"])
    assert api.pbc_calls() == [["GJ-D"]]


def test_keyless_torn_fragment_with_one_open_intent_is_reconciled(data_dir, monkeypatch):
    api = FakeApi()
    gw = gateway(api)
    kill_append(monkeypatch, gw)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-1"])
    with (data_dir / "practice" / "state" / "pbc.jsonl").open("a") as handle:
        handle.write('{"entr')

    reborn = gateway(api)
    reborn.request(["GJ-1"])

    assert reborn.held("GJ-1") and gateway(api).units_used() == 1
    keys = pbc_keys(api)
    assert keys[0] == keys[1]


def test_keyless_torn_fragment_with_two_open_intents_refuses(data_dir):
    state = data_dir / "practice" / "state"
    gateway(FakeApi())  # creates the state dir
    with (state / "pbc.pending.jsonl").open("w") as handle:
        for key, entry in (("k-1", "GJ-1"), ("k-2", "GJ-2")):
            handle.write(json.dumps({"op": "intent", "key": key, "entry_ids": [entry], "at": "now"}) + "\n")
    (state / "pbc.jsonl").write_text('{"entr')
    api = FakeApi()

    with pytest.raises(PbcError, match="pbc.jsonl"):
        gateway(api).request(["GJ-1"])
    assert api.calls == []


@pytest.mark.parametrize(("reported", "expected"), [(None, 1), ("3", 1), (0, 1), (True, 1), (2, 2)])
def test_units_are_at_least_one_per_id(reported, expected):
    api = FakeApi()

    def answer(ids):
        body = api.default_pbc(ids).json()
        body["metered"]["transaction_units"] = reported
        return httpx.Response(200, json=body)

    api.pbc_responses = [answer]
    gw = gateway(api)
    gw.request(["GJ-1"])

    assert gw.units_used() == expected
    assert gateway(api).units_used() == expected


def test_dry_run_reports_pending_intents(monkeypatch):
    api = FakeApi()
    gw = gateway(api)
    kill_append(monkeypatch, gw)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-1"])
    api.calls.clear()

    dry = gateway(api, dry_run=True, unit_cap=2)
    dry.request(["GJ-2"])
    assert dry.would_replay == ["GJ-1"] and dry.would_send == ["GJ-2"]

    with pytest.raises(UnitCapExceeded, match="pending 1"):
        gateway(api, dry_run=True, unit_cap=1).request(["GJ-2"])
    assert api.calls == []


def test_cli_dry_run_prints_pending(monkeypatch, capsys):
    import functools

    from auditclue import run

    api = FakeApi()
    gw = gateway(api)
    kill_append(monkeypatch, gw)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-1"])
    monkeypatch.setattr(run, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(run, "PbcGateway", functools.partial(PbcGateway, transport=httpx.MockTransport(api)))

    run.main(["pbc", "practice", "GJ-2", "--unit-cap", "5", "--dry-run"])

    out = capsys.readouterr().out.splitlines()
    assert "GJ-1 would replay (pending)" in out and "GJ-2 would request" in out


# --- fix round 3 -------------------------------------------------------------------------------


def too_broad() -> httpx.Response:
    return httpx.Response(
        422, json={"code": "CLARIFICATION_REQUIRED", "reason": "too_broad", "message": "fewer", "retryable": False}
    )


def bad_body() -> httpx.Response:
    return httpx.Response(400, json={"code": "BAD_REQUEST", "message": "bad body", "retryable": False})


def cli(monkeypatch, api: FakeApi):
    import functools

    from auditclue import run

    monkeypatch.setattr(run, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(run, "PbcGateway", functools.partial(PbcGateway, transport=httpx.MockTransport(api)))
    return run


def get_stuck(api: FakeApi, entry: str = "GJ-BAD") -> str:
    """A transient 503, then a rejection the server will always repeat: the intent stays open."""
    api.pbc_responses = [retryable(503), bad_body()]
    with pytest.raises(PbcError):
        gateway(api).request([entry])
    return pbc_keys(api)[0]


def test_single_id_too_broad_is_definitive_even_after_ambiguity(data_dir):
    api = FakeApi()
    api.pbc_responses = [retryable(503), too_broad()]

    with pytest.raises(PbcError, match="GJ-BIG has more than 50 documents"):
        gateway(api).request(["GJ-BIG"])

    assert not gateway(api).held("GJ-BIG")
    api.calls.clear()
    gateway(api, unit_cap=1).request(["GJ-OK"])  # nothing pending: the cap is free and nothing is replayed
    assert api.pbc_calls() == [["GJ-OK"]]


def test_stuck_intent_error_names_ids_key_file_and_command(data_dir):
    api = FakeApi()
    key = get_stuck(api)
    api.calls.clear()
    api.pbc_responses = [bad_body()]

    with pytest.raises(PbcError) as excinfo:
        gateway(api).request(["GJ-GOOD"])

    message = str(excinfo.value)
    assert "GJ-BAD" in message and key in message
    assert str(data_dir / "practice" / "state" / "pbc.pending.jsonl") in message
    assert f"pbc-resolve practice {key}" in message
    assert api.pbc_calls() == [["GJ-BAD"]]  # replayed, refused, nothing new sent


def test_dry_run_reports_blocked_by_pending_intent(data_dir):
    api = FakeApi()
    key = get_stuck(api)
    api.calls.clear()

    dry = gateway(api, dry_run=True)
    dry.request(["GJ-GOOD"])

    assert dry.would_send == []
    assert dry.would_block == {"GJ-GOOD": key}
    assert dry.would_replay == ["GJ-BAD"]
    assert api.calls == []


def test_dry_run_runs_the_problem_check(data_dir):
    api = FakeApi()
    gateway(api).request(["GJ-A"])
    with (data_dir / "practice" / "state" / "pbc.jsonl").open("a") as handle:
        handle.write('{"entry_ids": ["GJ-X"], "idem')

    with pytest.raises(PbcError, match="pbc.jsonl"):
        gateway(api, dry_run=True).request(["GJ-B"])


def test_cli_dry_run_prints_blocked(monkeypatch, capsys):
    api = FakeApi()
    key = get_stuck(api)
    run = cli(monkeypatch, api)

    run.main(["pbc", "practice", "GJ-GOOD", "--unit-cap", "5", "--dry-run"])

    out = capsys.readouterr().out.splitlines()
    assert f"GJ-GOOD blocked by pending intent {key}" in out
    assert "GJ-BAD would replay (pending)" in out
    assert "GJ-GOOD would request" not in out


def test_cli_dry_run_over_cap_still_lists_pending(monkeypatch, capsys):
    api = FakeApi()
    get_stuck(api)
    run = cli(monkeypatch, api)

    with pytest.raises(SystemExit):
        run.main(["pbc", "practice", "GJ-GOOD", "--unit-cap", "1", "--dry-run"])

    captured = capsys.readouterr()
    assert "GJ-BAD would replay (pending)" in captured.out
    assert "UnitCapExceeded" in captured.err


def test_pbc_resolve_uncharged_closes_intent(monkeypatch, capsys):
    api = FakeApi()
    key = get_stuck(api)
    run = cli(monkeypatch, api)
    api.server_units = 0

    run.main(["pbc-resolve", "practice", key])

    out = capsys.readouterr().out
    assert "server units now 0" in out and "server units at last logged request none" in out
    assert "local units 0" in out
    gw = gateway(api, unit_cap=1)
    assert not gw.held("GJ-BAD")
    api.calls.clear()
    gw.request(["GJ-GOOD"])
    assert api.pbc_calls() == [["GJ-GOOD"]]


def test_pbc_resolve_refuses_when_server_charged_more(monkeypatch, capsys, data_dir):
    api = FakeApi()
    key = get_stuck(api)
    run = cli(monkeypatch, api)
    api.server_units = 1

    with pytest.raises(SystemExit) as excinfo:
        run.main(["pbc-resolve", "practice", key])

    assert excinfo.value.code not in (0, None)
    assert "--charged" in capsys.readouterr().err
    assert "manual" not in state_file(data_dir, "pbc.pending.jsonl")


def test_pbc_resolve_charged_marks_held_and_counts_units(monkeypatch, capsys):
    api = FakeApi()
    key = get_stuck(api)
    run = cli(monkeypatch, api)
    api.server_units = 1

    run.main(["pbc-resolve", "practice", key, "--charged"])

    gw = gateway(api, unit_cap=2)
    assert gw.held("GJ-BAD") and gw.units_used() == 1
    assert gw.documents_for("GJ-BAD") == []
    api.calls.clear()
    gw.request(["GJ-BAD", "GJ-GOOD"])
    assert api.pbc_calls() == [["GJ-GOOD"]]
    assert gateway(api).units_used() == 2


def test_pbc_resolve_unknown_key_and_final_guard(monkeypatch, capsys):
    api = FakeApi()
    run = cli(monkeypatch, api)

    with pytest.raises(SystemExit):
        run.main(["pbc-resolve", "practice", "no-such-key"])
    assert "no-such-key" in capsys.readouterr().err

    with pytest.raises(SystemExit):
        run.main(["pbc-resolve", "final", "k"])
    assert "FinalNotAllowed" in capsys.readouterr().err
    assert api.calls == []


# --- fix round 4 -------------------------------------------------------------------------------


def resolve(run, key: str, *flags: str) -> None:
    run.main(["pbc-resolve", "practice", key, *flags])


def test_probe_c_charged_refused_when_nothing_unaccounted(monkeypatch, capsys, data_dir):
    api = FakeApi()
    key1 = get_stuck(api, "GJ-B1")  # never charged: server 0, local 0
    run = cli(monkeypatch, api)

    with pytest.raises(SystemExit):
        resolve(run, key1, "--charged")
    assert "nothing unaccounted" in capsys.readouterr().err
    assert gateway(api).units_used() == 0 and not gateway(api).held("GJ-B1")
    resolve(run, key1)  # correctly closed as not charged
    capsys.readouterr()

    api.calls.clear()
    key2 = get_stuck(api, "GJ-B2")  # served, response lost, then a 400 on the same call
    api.server_units = 1
    with pytest.raises(SystemExit):
        resolve(run, key2)  # server 1 > local 0: must not be closed as "not charged"
    assert "--charged" in capsys.readouterr().err
    resolve(run, key2, "--charged")

    api.calls.clear()
    gw = gateway(api, unit_cap=5)
    gw.request(["GJ-B2", "GJ-C"])
    assert api.pbc_calls() == [["GJ-C"]]  # B2 is never sent again
    assert gw.units_used() == 2 and api.server_units == 2


def test_resolve_refuses_when_server_total_is_below_baseline(monkeypatch, capsys):
    api = FakeApi()
    key = get_stuck(api)
    run = cli(monkeypatch, api)
    api.server_units = 0
    gw = gateway(api)
    assert gw.units_used() == 0
    # local ahead of the server (fallback baseline = local units)
    monkeypatch.setattr(PbcGateway, "units_used", lambda self: 1)

    for flags in ((), ("--charged",)):
        with pytest.raises(SystemExit):
            resolve(run, key, *flags)
        assert "totals disagree" in capsys.readouterr().err


def test_resolve_uses_last_logged_server_total_as_baseline(monkeypatch, capsys, data_dir):
    api = FakeApi()
    api.server_units = 4  # units spent before this log existed (or by another machine)
    gateway(api).request(["GJ-A"])  # logged answer carries usage.transaction_units == 5; local units 1
    api.calls.clear()
    key = get_stuck(api)
    run = cli(monkeypatch, api)

    with pytest.raises(SystemExit):
        resolve(run, key, "--charged")  # server 5 == last logged 5: nothing unaccounted
    assert "nothing unaccounted" in capsys.readouterr().err

    resolve(run, key)  # a local-only comparison (5 > 1) would wrongly refuse here
    out = capsys.readouterr().out
    assert "server units now 5" in out and "server units at last logged request 5" in out
    assert "local units 1" in out and "not charged" in out


def test_resolve_server_moved_since_last_logged_request(monkeypatch, capsys):
    api = FakeApi()
    gateway(api).request(["GJ-A"])  # server and log both at 1
    api.calls.clear()
    key = get_stuck(api)
    api.server_units = 2  # the stuck request was charged
    run = cli(monkeypatch, api)

    with pytest.raises(SystemExit):
        resolve(run, key)
    assert "--charged" in capsys.readouterr().err

    resolve(run, key, "--charged")
    gw = gateway(api)
    assert gw.held("GJ-BAD") and gw.units_used() == 2
    assert gw.log()[-1]["server_usage"]["transaction_units"] == 2  # the new baseline


def test_resolve_repairs_torn_tail_first(monkeypatch, capsys, data_dir):
    api = FakeApi()
    gw = gateway(api)

    def torn(entry):
        line = json.dumps(entry)
        with (data_dir / "practice" / "state" / "pbc.jsonl").open("a") as handle:
            handle.write(line[: len(line) // 2])
        raise KeyboardInterrupt("power cut mid-write")

    monkeypatch.setattr(gw, "_append_log", torn)
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-T"])  # served (server 1), log line torn
    key = pbc_keys(api)[0]
    run = cli(monkeypatch, api)

    resolve(run, key, "--charged")

    reborn = gateway(api, unit_cap=5)
    assert reborn._problem is None and reborn.held("GJ-T")
    api.calls.clear()
    reborn.request(["GJ-U"])
    assert api.pbc_calls() == [["GJ-U"]]


def test_resolve_refuses_on_unexplained_log_line(monkeypatch, capsys, data_dir):
    api = FakeApi()
    key = get_stuck(api)
    with (data_dir / "practice" / "state" / "pbc.jsonl").open("a") as handle:
        handle.write("not json\n")
    run = cli(monkeypatch, api)
    api.calls.clear()

    with pytest.raises(SystemExit):
        resolve(run, key)

    assert "pbc.jsonl" in capsys.readouterr().err
    assert api.calls == []


@pytest.mark.parametrize("bad", [True, -1, "3", None])
def test_server_usage_rejects_bad_totals(monkeypatch, capsys, bad):
    api = FakeApi()
    key = get_stuck(api)
    api.usage_override = {**api.usage(), "transaction_units": bad}
    run = cli(monkeypatch, api)

    with pytest.raises(SystemExit):
        resolve(run, key)

    assert "transaction_units" in capsys.readouterr().err


def test_resolve_with_two_open_intents_never_reopens_a_charged_one(monkeypatch, capsys):
    api = FakeApi()
    gateway(api).request(["GJ-A"])  # server and log at 1
    api.calls.clear()
    key1 = get_stuck(api, "GJ-S1")
    api.calls.clear()
    # the second stuck intent is recorded without replaying the first (as a second machine would)
    api.pbc_responses = [retryable(503), bad_body()]
    gw2 = gateway(api)
    monkeypatch.setattr(gw2, "_open", {})
    monkeypatch.setattr(gw2, "_load", lambda: None)
    with pytest.raises(PbcError):
        gw2.request(["GJ-S2"])
    key2 = pbc_keys(api)[0]
    assert key1 != key2
    api.server_units = 2  # exactly one of the two was charged; we cannot tell which
    run = cli(monkeypatch, api)

    resolve(run, key1, "--charged")
    capsys.readouterr()
    with pytest.raises(SystemExit):
        resolve(run, key2)  # the movement is still unexplained for key2: must not close as not charged
    assert "--charged" in capsys.readouterr().err
    resolve(run, key2, "--charged")

    api.calls.clear()
    final = gateway(api, unit_cap=10)
    final.request(["GJ-S1", "GJ-S2"])
    assert api.pbc_calls() == []  # neither is ever re-sent (conservative: local over-counts by one)
    assert final.units_used() == 3
    assert final.last_logged_server_total() == 2  # the real total once nothing is left open


def test_held_index_follows_every_log_change(data_dir):
    """Task 45: `held`/`documents_for` use an index of the log; it is rebuilt after this process appends and after
    a re-read sees another process's line, and answers exactly as the linear scan did."""
    api = FakeApi()
    gw = gateway(api)
    other = gateway(api)
    assert not gw.held("GJ-1") and gw.documents_for("GJ-1") == []
    gw.request(["GJ-1"])  # this process appends: seen at once
    assert gw.held("GJ-1") and len(gw.documents_for("GJ-1")) == 2
    other.request(["GJ-2"])  # another process appends: re-read under the lock before deciding
    assert not gw.held("GJ-2")  # as before: the in-memory log is the state until the next re-read
    gw.request(["GJ-2"])
    assert gw.held("GJ-2") and api.pbc_calls() == [["GJ-1"], ["GJ-2"]]
    for entry_id in ("GJ-1", "GJ-2", "GJ-3", "GJ"):
        assert gw.held(entry_id) == any(entry_id in e["entry_ids"] for e in gw._log)
    gw._log[0]["entry_ids"] = "GJ-1"  # not a list (hand-edited): the old scan, substring semantics and all
    gw._log.append(dict(gw._log[0]))
    assert gw.held("GJ") and gw.held("GJ-1")


def test_replay_pending_finishes_an_open_intent_and_sends_nothing_new(data_dir, monkeypatch):
    """Task 51 (gemreview2 neon 7 / carbon 8): a restart replays the crashed POST before the loop closes its step."""
    api = FakeApi()
    gw = gateway(api)
    monkeypatch.setattr(gw, "_append_log", lambda entry: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        gw.request(["GJ-1"])
    reborn = gateway(api)
    assert reborn.pending_ids() == ["GJ-1"] and not reborn.held("GJ-1")
    assert reborn.replay_pending() == ["GJ-1"]
    assert reborn.held("GJ-1") and reborn.units_used() == 1 and reborn.pending_ids() == []
    keys = pbc_keys(api)
    assert api.pbc_calls() == [["GJ-1"], ["GJ-1"]] and keys[0] == keys[1]
    assert gateway(api).replay_pending() == []  # nothing open: nothing sent
    assert api.pbc_calls() == [["GJ-1"], ["GJ-1"]]
    assert gateway(api, dry_run=True).replay_pending() == []

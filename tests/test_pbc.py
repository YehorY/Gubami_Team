import hashlib
import json

import httpx
import pytest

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

    def pbc_calls(self) -> list[list[str]]:
        return [json.loads(r.content)["transaction_ids"] for r in self.calls if r.url.path.endswith("/pbc")]

    def default_pbc(self, ids: list[str]) -> httpx.Response:
        docs = [doc_json(self.dataset, f"d-{i}-{n}", f"invoice {n}.pdf") for i in ids for n in range(self.docs_per_id)]
        return httpx.Response(200, json=ready(self.dataset, ids, docs))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.url.path.endswith("/pbc"):
            ids = json.loads(request.content)["transaction_ids"]
            if self.pbc_responses:
                override = self.pbc_responses.pop(0)
                return override(ids) if callable(override) else override
            return self.default_pbc(ids)
        document_id = request.url.path.rsplit("/", 1)[1]
        body = file_bytes(document_id)
        return httpx.Response(200, content=body, headers={"X-Content-SHA256": hashlib.sha256(body).hexdigest()})


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("auditclue.pbc.time.sleep", lambda seconds: None)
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


def test_total_cap_enforces_cumulative_limit_across_runs():
    api = FakeApi()
    gw1 = gateway(api, unit_cap=5, total_cap=2)
    gw1.request(["GJ-1", "GJ-2"])
    assert gw1.units_used() == 2

    # Second gateway instance (new run) sees cumulative 2 units in pbc.jsonl and refuses GJ-3
    api.calls.clear()
    gw2 = gateway(api, unit_cap=5, total_cap=2)
    with pytest.raises(UnitCapExceeded, match="cumulative total cap"):
        gw2.request(["GJ-3"])
    assert api.calls == []
    assert gw2.units_used() == 2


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

    run.main(["pbc", "practice", "GJ-1", "GJ-2", "--unit-cap", "1", "--dry-run"])
    out = capsys.readouterr().out.splitlines()
    assert "GJ-2 would request" in out and out[-1] == "units 1"

"""Task 63: a pytest plugin that records every reasoning text a test suite generates (and, for a payload, its
document_ids) into the JSON-lines file named by TASK63_CAPTURE. Used by tests/test_task63_texts.py, which runs other
suites in their own processes with `-p task63_capture`; it changes nothing the suites do."""

import json
import os

import pytest


def _record(row: dict) -> None:
    path = os.environ.get("TASK63_CAPTURE")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    from auditclue import accuse

    if getattr(accuse, "_task63_wrapped", False):
        return
    write, build = accuse.write_reasoning, accuse.build_payload

    def write_reasoning(case, people, llm=None, **kw):
        text = write(case, people, llm, **kw)
        _record({"kind": "reasoning", "person_id": case.person_id, "name": accuse._name(case, people),
                 "promoted": kw.get("promotion") is not None, "text": text})
        return text

    def build_payload(case, people, reasoning, **kw):
        payload = build(case, people, reasoning, **kw)
        _record({"kind": "payload", "person_id": case.person_id, "name": accuse._name(case, people),
                 "text": payload.get("reasoning", ""), "document_ids": list(payload.get("document_ids") or []),
                 "received": sorted(kw.get("received") or [])})
        return payload

    accuse.write_reasoning, accuse.build_payload = write_reasoning, build_payload
    accuse._task63_wrapped = True

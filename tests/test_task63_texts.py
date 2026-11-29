"""Task 63: pattern checks over EVERY accusation text the suites can generate: the text suites run in their own
processes with the `task63_capture` plugin (every write_reasoning / build_payload output recorded), the training cases
through their runner (budgeted, with documents, with message reading), and the practice payloads when
TASK63_PRACTICE_PAYLOADS names a preview file (`accuse practice --preview --out ...`). Each check is a rule of the
template, not of one case: dates as "28 Feb 2025", amounts with thousands separators, addresses with commas, no
internal party ids in prose, no bare document id outside its brackets, no "journal(s)" or "->", no "their" right after
another person's name, the scale line second, no knowledge denied next to the person's own quoted words, every cited
document listed, at most 4,000 characters, and each "Not to blame" sentence cited or one of the two generic forms."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SUITES = ["test_accuse", "test_accomplices", "test_promotion", "test_task46_review", "test_task50_texts",
          "test_task54_texts", "test_task57", "test_withdrawal", "test_crosschecks_journals", "test_scheme_chains"]
TRAINING = ["T01", "T02", "T03", "T05", "T06", "T07", "T08", "T09", "T12"]


def _env(extra: dict) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_API_KEY", "GEMINI_API_KEY_FALLBACK",
                                                             "AUDIT_CLUE_TOKEN", "TAVILY_API_KEY")}
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / "tests")])
    return {**env, **extra}


@pytest.fixture(scope="module")
def texts(tmp_path_factory) -> list[dict]:
    root = tmp_path_factory.mktemp("task63")

    def suite(name):
        out = root / f"{name}.jsonl"
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "task63_capture", "-p", "no:cacheprovider",
                        str(ROOT / "tests" / f"{name}.py")], cwd=ROOT, capture_output=True, timeout=1500,
                       env=_env({"TASK63_CAPTURE": str(out), "AUDIT_CLUE_DATA_DIR": str(root / name / "data")}))
        rows = [json.loads(x) for x in out.read_text().splitlines()] if out.exists() else []
        return [{**r, "source": name} for r in rows]

    def training(case):
        out = root / f"{case}.json"
        subprocess.run([sys.executable, "-m", "tests.training.runner", case, str(root / case), str(out)], cwd=ROOT,
                       env=_env({"AUDIT_CLUE_DATA_DIR": str(root / case / "data")}), capture_output=True,
                       timeout=1800)
        result = json.loads(out.read_text()) if out.exists() else {}
        return [{"kind": "reasoning", "source": f"{case}/{key}", "person_id": pid, "text": t["text"],
                 "promoted": bool(t.get("promoted"))}
                for key in ("texts", "oracle_texts", "messages_texts") for pid, t in (result.get(key) or {}).items()
                if t.get("text")]

    with ThreadPoolExecutor(max_workers=min(6, os.cpu_count() or 2)) as pool:
        found = [r for rows in pool.map(suite, SUITES) for r in rows]
        found += [r for rows in pool.map(training, TRAINING) for r in rows]
    practice = os.environ.get("TASK63_PRACTICE_PAYLOADS")
    if practice and Path(practice).exists():
        for row in json.loads(Path(practice).read_text()):
            p = row["payload"]
            found.append({"kind": "payload", "source": "practice", "person_id": row["person_id"], "name": p["name"],
                          "text": p["reasoning"], "document_ids": p["document_ids"]})
    return found


# The suites that check how the template reacts to hostile or broken input (the limit, unbalanced quotes, raw
# record values) still have to keep the hard rules (length, citations); only the reader-form rules skip those texts.
def _prose(text: str) -> str:
    """The text outside quotations and outside bracketed citations."""
    parts = text.split('"')
    outside = " ".join(p for i, p in enumerate(parts) if i % 2 == 0) if len(parts) % 2 else text
    return re.sub(r"\[[^\]\n]*\]", " ", outside)


def _hostile(text: str) -> bool:
    return text.count('"') % 2 == 1 or "…" in text


def test_the_suites_generate_texts(texts):
    sources = {r["source"].split("/")[0] for r in texts}
    assert {"test_accuse", "test_task50_texts", "test_task54_texts"} <= sources
    assert any(s.startswith("T0") for s in sources)
    assert len(texts) > 50


def test_every_text_is_within_the_limit(texts):
    assert [r["source"] for r in texts if len(r["text"]) > 4000] == []


def test_no_iso_date_and_no_amount_without_thousands_separator(texts):
    bad = []
    for r in texts:
        if _hostile(r["text"]):
            continue
        prose = _prose(r["text"])
        for m in re.finditer(r"(?<![\w-])\d{4}-\d{2}-\d{2}(?![\w-])|(?<![\w.,-])\d{4,}\.\d{2}(?![\w.])", prose):
            bad.append((r["source"], m.group(0)))
    assert bad == []


def test_addresses_ids_and_machine_forms(texts):
    bad = []
    for r in texts:
        if _hostile(r["text"]):
            continue
        prose = _prose(r["text"])
        for pattern in (r"\d+ [A-Z][\w ]*(?:Lane|Street|Avenue|Road|Way|Drive); [A-Z]", r"\((?:supplier|customer)-",
                        r"\bdoc-[0-9a-z]+", r"\w\(s\)", r"->", r"Source account ", r"\bgives? shipped on\b",
                        r"certifies, is measured by"):
            m = re.search(pattern, prose)
            if m:
                bad.append((r["source"], pattern, prose[max(0, m.start() - 40):m.end() + 20]))
    assert bad == []


def test_a_person_id_only_at_the_accused_persons_first_mention(texts):
    bad = []
    for r in texts:
        if _hostile(r["text"]):
            continue
        ids = re.findall(r"\((p-\d+)\)", _prose(r["text"]))
        if len(ids) > 1 or (ids and ids[0] != r["person_id"]):
            bad.append((r["source"], ids))
    assert bad == []


def test_no_their_right_after_another_persons_name(texts):
    """Heuristic: in a clause that does not start with that person, "<Other Name>, their" or "<Other Name> ... paid
    into their" reads as the other person's."""
    bad = []
    for r in texts:
        name = r.get("name") or ""
        for clause in re.split(r"[;.]\s", _prose(r["text"])):
            for m in re.finditer(r"\b([A-Z][a-z]+ [A-Z]\. [A-Z][a-z]+)\b[^;]{0,40}?\btheir\b", clause):
                other = m.group(1)
                if other == name or clause.lstrip().startswith(other) or "only holds" in clause:
                    continue
                if re.search(rf"{re.escape(other)}(?:,| paid into| \(p-\d+\) paid into)", clause):
                    bad.append((r["source"], clause[:160]))
    assert bad == []


def test_the_scale_line_is_the_second_line(texts):
    bad = [(r["source"], r["text"].split("\n")[1][:80]) for r in texts
           if "\nWhat the records show:" in r["text"] and not r["text"].split("\n")[1].startswith("Scale: ")
           and not r["text"].split("\n")[1].startswith("What the records show:")]
    assert bad == []
    assert sum(1 for r in texts if "\nScale: " in r["text"]) > len(texts) // 2


def test_knowledge_is_never_denied_next_to_the_persons_own_quoted_words(texts):
    bad = []
    for r in texts:
        name = r.get("name") or ""
        if not name:
            continue
        own = re.search(rf"{re.escape(name)} (?:wrote|replied)[^\n]*?: \"", r["text"])
        denied = re.search(r"No document shows[^.]*\bknew\b", r["text"])
        if own and denied:
            bad.append(r["source"])
    assert bad == []


def test_why_this_is_not_an_error_never_stands_on_repetition_alone(texts):
    bad = [r["source"] for r in texts for line in r["text"].split("\n")
           if line.startswith("Why this is not an error: It happened")]
    assert bad == []


def test_every_cited_document_is_listed(texts):
    bad = []
    for r in texts:
        if r["kind"] != "payload":
            continue
        cited = set(re.findall(r"doc-[0-9a-z]+", " ".join(re.findall(r"\[[^\]\n]*\]", r["text"]))))
        if "received" in r:  # a suite may build the payload from fewer received documents than the text cites
            cited &= set(r["received"])
        missing = cited - set(r["document_ids"])
        if missing:
            bad.append((r["source"], sorted(missing)))
    assert bad == []


GENERIC = re.compile(r"(?:keyed the entries as their job|approved (?:them|the entries) in the ordinary chain|updated the "
                     r"staff records as their job)[^.]*; no document shows (?:any of them|them) (?:arranging the "
                     r"payments|arranging them|making or instructing them)\.$|only holds the account; no document shows them "
                     r"arranging the payments or knowing of them\.$")


def test_each_not_to_blame_sentence_is_cited_or_one_of_the_generic_forms(texts):
    from auditclue.accuse import _sentences

    bad = []
    for r in texts:
        line = next((x for x in r["text"].split("\n") if x.startswith("Not to blame: ")), "")
        for sentence in _sentences(line.removeprefix("Not to blame: ")):
            if "[" in sentence or GENERIC.search(sentence) or "declared it on the disclosures register" in sentence:
                continue
            bad.append((r["source"], sentence))
        assert "gaining from them" not in line and "acted on " not in line
    assert bad == []

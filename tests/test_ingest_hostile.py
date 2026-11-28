"""Task 31: a company file must not be able to run SQL or write outside the case folder.

Ledger headers reach SQL as backtick identifiers (`_ident`), record cells as string literals (`_quote`), record file
and folder names as snake-cased table names; the records zip is extracted member by member.
"""
import gzip
import json
import shutil
import zipfile
from pathlib import Path

import pytest
from chdb import session as chs

from auditclue import ingest as ingest_mod
from auditclue.ingest import _ident, _quote, ingest, open_db

FIXTURES = Path(__file__).parent / "fixtures"
MINI_LEDGER = (FIXTURES / "mini_ledger.csv").read_text()

def _one(sql: str):
    """One query on a throwaway session, closed again (chDB keeps one connection per process)."""
    db = chs.Session()
    try:
        return json.loads(db.query(sql, "JSONEachRow").data())
    finally:
        db.close()


HOSTILE = [
    "plain",
    "back`tick",
    "ends with backslash\\",
    "\\`",
    "quote'single",
    'quote"double',
    "semi; DROP TABLE entries; --",
    "comment -- tail",
    "block /* open",
    "close */ x",
    "date \\` ) AS x FROM system.one; SELECT throwIf(1, 'INJECTED') --",
    "newline\nin name",
    "tab\tname",
]


@pytest.mark.parametrize("name", HOSTILE)
def test_ident_round_trips_every_name(name):
    got = _one(f"SELECT 1 AS {_ident(name)}")
    assert list(got) == [name]


@pytest.mark.parametrize("name", HOSTILE)
def test_ident_inside_a_quoted_structure_round_trips(name):
    structure = f"{_ident(name)} String"  # the shape `_ledger_source` passes to file(..., structure)
    got = _one(f"SELECT * FROM format(CSV, {_quote(structure)}, 'v')")
    assert got == {name: "v"}


@pytest.mark.parametrize("value", HOSTILE + ["nul\x00byte", "\\'", "''", "\\\\"])
def test_quote_round_trips_every_value(value):
    got = _one(f"SELECT {_quote(value)} AS v")
    assert got["v"] == value


@pytest.fixture
def practice_case(tmp_path, monkeypatch):
    monkeypatch.setenv("AUDIT_CLUE_DATA_DIR", str(tmp_path))
    case = tmp_path / "practice"
    (case / "raw").mkdir(parents=True)
    shutil.copytree(FIXTURES / "records", case / "records")
    return case


def _write_ledger(case: Path, text: str) -> None:
    with gzip.open(case / "raw" / "ledger.csv.gz", "wt", encoding="utf-8") as f:
        f.write(text)


def _csv_field(text: str) -> str:
    return '"' + text.replace('"', '""') + '"'


def _rows(sql: str) -> list[list[str]]:
    db = open_db("practice")
    try:
        return [line.split("\t") for line in db.query(sql, "TSV").data().splitlines()]
    finally:
        db.close()


def test_ingest_loads_a_ledger_whose_extra_headers_are_hostile(practice_case):
    extra = [h for h in HOSTILE if "\n" not in h and "\t" not in h]
    lines = MINI_LEDGER.splitlines()
    header = lines[0] + "," + ",".join(_csv_field(h) for h in extra)
    body = [line + "," + ",".join(_csv_field(f"v{i}") for i in range(len(extra))) for line in lines[1:]]
    _write_ledger(practice_case, "\n".join([header, *body]) + "\n")

    counts = ingest("practice")

    assert counts["ledger_lines"] == 5 and counts["entries"] == 2
    assert _rows("SELECT count() FROM entries") == [["2"]]


def test_ingest_stores_hostile_record_cells_and_names_verbatim(practice_case):
    _write_ledger(practice_case, MINI_LEDGER)
    staff = practice_case / "records" / "company" / "staff-directory.csv"
    evil_names = ["O'Brien; DROP TABLE entries; --", "back`tick \\", "x */ /* y", "\\'); SELECT 1; --"]
    header = "Person ID,Employee no,Name,Title,Department,Site,Manager," + _csv_field("Bad`col\\'; --")
    rows = [f"p-00{i + 3},{2000 + i},{_csv_field(n)},Clerk,Finance,Head office,,{_csv_field(n)}"
            for i, n in enumerate(evil_names)]
    staff.write_text(staff.read_text().rstrip("\n").split("\n\n")[0] + "\n\n" + header + "\n"
                     + "\n".join(rows) + "\n", encoding="utf-8")
    folder = practice_case / "records" / "a`b'; DROP TABLE entries; --"
    folder.mkdir()
    (folder / "all.csv").write_text("Name\n" + _csv_field("x'; --") + "\n", encoding="utf-8")

    counts = ingest("practice")

    assert counts["entries"] == 2
    db = open_db("practice")
    try:
        got = [json.loads(line) for line in db.query("SELECT name, bad_col FROM staff ORDER BY person_id",
                                                     "JSONEachRow").data().splitlines()]
    finally:
        db.close()
    assert [r["name"] for r in got] == evil_names
    assert [r["bad_col"] for r in got] == evil_names
    columns = [r[0] for r in _rows("SELECT name FROM system.columns WHERE table = 'staff' ORDER BY position")]
    assert all(set(c) <= set("abcdefghijklmnopqrstuvwxyz0123456789_") for c in columns)
    tables = {r[0] for r in _rows("SELECT name FROM system.tables WHERE database = currentDatabase()")}
    assert "a_b_drop_table_entries" in tables and "entries" in tables


def _zip_with(path: Path, members: dict[str, bytes], symlink: str | None = None) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
        if symlink is not None:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/etc")


@pytest.mark.parametrize("member", ["../escaped.csv", "/tmp/absolute.csv", "company/../../escaped.csv",
                                    "..\\escaped.csv"])
def test_records_zip_member_outside_the_records_folder_is_refused(practice_case, member):
    shutil.rmtree(practice_case / "records")
    (practice_case / "records").mkdir()
    _zip_with(practice_case / "raw" / "records.zip", {"index.csv": b"path,kind\n", member: b"x\n"})

    with pytest.raises(ValueError, match="records.zip"):
        ingest_mod._unzip_records_if_missing(practice_case)

    assert not (practice_case / "escaped.csv").exists()
    assert not (practice_case.parent / "escaped.csv").exists()
    assert not any((practice_case / "records").iterdir())


def test_records_zip_symlink_member_is_refused(practice_case):
    shutil.rmtree(practice_case / "records")
    (practice_case / "records").mkdir()
    _zip_with(practice_case / "raw" / "records.zip", {"index.csv": b"path,kind\n"}, symlink="company")

    with pytest.raises(ValueError, match="records.zip"):
        ingest_mod._unzip_records_if_missing(practice_case)


def test_records_zip_bomb_is_refused(practice_case, monkeypatch):
    monkeypatch.setattr(ingest_mod, "RECORDS_ZIP_MAX_BYTES", 1000)
    shutil.rmtree(practice_case / "records")
    (practice_case / "records").mkdir()
    _zip_with(practice_case / "raw" / "records.zip", {"index.csv": b"path,kind\n", "big.csv": b"0" * 5000})

    with pytest.raises(ValueError, match="records.zip"):
        ingest_mod._unzip_records_if_missing(practice_case)
    assert not (practice_case / "records" / "big.csv").exists()


def test_records_zip_with_ordinary_members_still_extracts(practice_case):
    _write_ledger(practice_case, MINI_LEDGER)
    shutil.make_archive(str(practice_case / "raw" / "records"), "zip", practice_case / "records")
    shutil.rmtree(practice_case / "records")

    counts = ingest("practice")

    assert counts["disclosures"] == 1 and counts["staff"] == 2


def test_ledger_header_without_a_newline_is_capped(practice_case):
    _write_ledger(practice_case, ",".join(f"column{i}" for i in range(100_000)))

    with pytest.raises(ValueError, match="header line is longer than"):
        ingest("practice")

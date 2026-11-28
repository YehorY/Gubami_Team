from decimal import Decimal

import pytest
from chdb import session as chs

from auditclue import parsing

AMOUNTS = [
    (".", "1234.56", "1234.56"), (".", "1,234.56", "1234.56"), (".", "$1,234.56", "1234.56"),
    (".", "(1,234.56)", "-1234.56"), (".", "-12.5", "-12.50"), (".", "12.50-", "-12.50"),
    (".", "1'234.56", "1234.56"), (".", "USD 7", "7.00"), (".", "", "0"),
    (",", "1.234,56", "1234.56"), (",", "1 234,56", "1234.56"), (",", "€ 1.234,5", "1234.50"),
    (",", "(5,25)", "-5.25"), (",", "1234,56 EUR", "1234.56"),
    (".", "100.505", None), (".", "12a.50", None), (".", "1,23,4.50", None), (".", "(5.25", None),
    (".", "-5.25-", None), (".", "1.234,56", None), (",", "1,234.56", None),
]


@pytest.mark.parametrize(("decimal", "text", "expected"), AMOUNTS)
def test_parse_amount_and_its_sql_twin_agree(decimal, text, expected):
    want = None if expected is None else Decimal(expected)
    assert parsing.parse_amount(text, decimal) == want
    db = chs.Session()
    try:
        got = db.query(f"SELECT toString({parsing.amount_sql(parsing._sql_str(text), decimal)})", "CSV").data().strip()
    finally:
        db.close()
    assert got == ("\\N" if want is None else f'"{want.normalize() if want else 0}"'.replace('"0E', '"0'))


def _stats(values):
    db = chs.Session()
    try:
        rows = ", ".join(f"({parsing._sql_str(v)})" for v in values)
        sql = f"SELECT {', '.join(parsing.date_stats_sql('c'))} FROM values('c String', {rows}) FORMAT JSONCompact"
        import json
        return json.loads(db.query(sql).data())["data"][0]
    finally:
        db.close()


@pytest.mark.parametrize(("values", "fmt"), [
    (["2025-01-31", "2025-02-01"], "iso"),
    (["20250131"], "iso_basic"),
    (["31.01.2025", "01.02.2025"], "dmy"),
    (["01/31/2025", "02/01/2025"], "mdy"),
    (["31 Jan 2025", "February 1, 2025"], "written"),
    (["01.02.2025", "03.02.2025"], None),
])
def test_date_format_reads_the_order_from_parts_above_twelve(values, fmt):
    assert parsing.date_format(_stats(values), "d")[0] == fmt


@pytest.mark.parametrize("values", [["13.01.2025", "01.13.2025"], ["2025-01-31", "31.01.2025"], ["soon"]])
def test_date_format_rejects_mixed_or_contradicting_columns(values):
    with pytest.raises(ValueError):
        parsing.date_format(_stats(values), "d")

"""Dates and amounts as an unseen company exports them, decided once per column from the column's own values.

Used by `auditclue.ingest` for the ledger (ClickHouse expressions, so a million lines never pass through Python);
the same decisions are available in Python (`date_format`, `parse_amount`) for other readers. Day/month order of
registers read row by row lives in `auditclue.registers` (task 23); its rule is the same: a part above 12 decides.

Dates. Formats: ISO (2025-01-31, 2025/01/31, 20250131, optionally with a time), numeric day first or month first
(31.01.2025, 31/01/2025, 01/31/2025, two- or four-digit year), and written months (31 Jan 2025, January 31, 2025).
The order of a numeric column is read from values whose first or second part is above 12; a column with no such
value takes the order of another date column of the same file; otherwise the caller must ask (a guess could swap
day and month on every line). A column whose values contradict each other is an error.

Amounts. Accepted: 1234.56, 1,234.56, 1 234,56, 1.234,56, 1'234.56, -1234.56, 1234.56-, (1,234.56), with a
currency symbol or code before or after ($, EUR, ...). The decimal separator is decided once for all amount
columns of the file (a separator followed by one or two digits at the end of a value is the decimal one);
a file showing both is an error, and one that only shows three digits after a single separator (1,234 or 1.234)
must be told. Anything else is malformed.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

# ---------------------------------------------------------------- dates

TIME = r"(?:[ T][0-9:.]+(?:Z|[+-][0-9:]+)?)?"
ISO = rf"^\s*([0-9]{{4}})[-/.]([0-9]{{1,2}})[-/.]([0-9]{{1,2}}){TIME}\s*$"
ISO_BASIC = r"^\s*([0-9]{4})([0-9]{2})([0-9]{2})\s*$"
NUMERIC = rf"^\s*([0-9]{{1,2}})[-/.]([0-9]{{1,2}})[-/.]([0-9]{{4}}|[0-9]{{2}}){TIME}\s*$"
MONTHS = ("jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|january|february|march|april|june|july|august|"
          "september|october|november|december")
WRITTEN = rf"(?i)^\s*(?:[0-9]{{1,2}}\.?[ -]?(?:{MONTHS})\.?,?[ -]?[0-9]{{4}}|(?:{MONTHS})\.? [0-9]{{1,2}},? [0-9]{{4}}){TIME}\s*$"

DATE_FORMATS = ("iso", "iso_basic", "dmy", "mdy", "written")


class FormatUnclear(ValueError):
    """The values do not tell the format (the caller should ask, not guess)."""


def date_stats_sql(column: str) -> list[str]:
    """SELECT items (aliases prefixed by the column) counting the evidence `date_format` needs."""
    c = column
    q = _sql_str
    return [
        f"countIf(trimBoth({c}) != '')",
        f"countIf(match({c}, {q(ISO)}))",
        f"countIf(match({c}, {q(ISO_BASIC)}))",
        f"countIf(match({c}, {q(NUMERIC)}))",
        f"countIf(match({c}, {q(NUMERIC)}) AND toUInt32OrZero(extractGroups({c}, {q(NUMERIC)})[1]) > 12)",
        f"countIf(match({c}, {q(NUMERIC)}) AND toUInt32OrZero(extractGroups({c}, {q(NUMERIC)})[2]) > 12)",
        f"countIf(match({c}, {q(WRITTEN)}))",
        f"groupUniqArrayIf(5)({c}, trimBoth({c}) != '' AND NOT match({c}, {q(ISO)}) AND NOT match({c}, {q(ISO_BASIC)})"
        f" AND NOT match({c}, {q(NUMERIC)}) AND NOT match({c}, {q(WRITTEN)}))",
    ]


def date_format(stats: list, name: str) -> tuple[str | None, str]:
    """(format or None for 'numeric, order unknown', evidence text) from `date_stats_sql` results.

    Raises ValueError when values of different families are mixed or a numeric column contradicts itself."""
    filled, iso, basic, numeric, first_big, second_big, written, odd = stats
    filled, iso, basic, numeric, first_big, second_big, written = (
        int(x) for x in (filled, iso, basic, numeric, first_big, second_big, written))
    if not filled:
        return "iso", "column is empty"
    families = {k: n for k, n in (("iso", iso), ("iso_basic", basic), ("numeric", numeric), ("written", written)) if n}
    if odd or sum(families.values()) < filled:
        raise ValueError(f"column {name!r}: {filled - sum(families.values())} value(s) are not dates in a known "
                         f"format, e.g. {sorted(odd)}")
    if len(families) > 1:
        raise ValueError(f"column {name!r}: dates written in several formats ({', '.join(sorted(families))})")
    family = next(iter(families))
    if family != "numeric":
        return family, f"{families[family]} value(s) {'ISO' if family == 'iso' else family}"
    if first_big and second_big:
        raise ValueError(f"column {name!r}: numeric dates contradict each other ({first_big} value(s) have a first "
                         f"part above 12, {second_big} a second part above 12)")
    if first_big:
        return "dmy", f"day first: {first_big} of {numeric} value(s) have a first part above 12"
    if second_big:
        return "mdy", f"month first: {second_big} of {numeric} value(s) have a second part above 12"
    return None, f"numeric d/m order not shown: no part above 12 in {numeric} value(s)"


def date_sql(column: str, fmt: str) -> str:
    """A Nullable(Date) expression over the raw String column (NULL for a value that is no real date)."""
    q = _sql_str
    if fmt in ("iso", "iso_basic", "dmy", "mdy"):
        pattern = {"iso": ISO, "iso_basic": ISO_BASIC, "dmy": NUMERIC, "mdy": NUMERIC}[fmt]
        g = f"extractGroups({column}, {q(pattern)})"
        y, m, d = {"iso": (1, 2, 3), "iso_basic": (1, 2, 3), "dmy": (3, 2, 1), "mdy": (3, 1, 2)}[fmt]
        year = f"if(length({g}[{y}]) = 2, concat('20', {g}[{y}]), {g}[{y}])"
        iso = f"concat({year}, '-', leftPad({g}[{m}], 2, '0'), '-', leftPad({g}[{d}], 2, '0'))"
        return f"if(trimBoth({column}) = '', NULL, toDate(parseDateTimeOrNull({iso}, '%Y-%m-%d')))"
    if fmt == "written":
        return f"if(trimBoth({column}) = '', NULL, toDate(parseDateTimeBestEffortOrNull(trimBoth({column}))))"
    raise ValueError(f"unknown date format {fmt!r}")


# ---------------------------------------------------------------- amounts

CURRENCY = r"(?:[$€£¥₹]|[A-Za-z]{3})?"
_GROUP = {".": r"[,' \x{00A0}]", ",": r"[.' \x{00A0}]"}
DOT_EVIDENCE = r"[.][0-9]{1,2}\s*\)?\s*-?\s*" + CURRENCY + r"\s*\)?$|[0-9],[0-9]{3}[.,]"
COMMA_EVIDENCE = r",[0-9]{1,2}\s*\)?\s*-?\s*" + CURRENCY + r"\s*\)?$|[0-9][.][0-9]{3}[.,]"
AMBIGUOUS = r"^[^.,]*[0-9][.,][0-9]{3}[^0-9.,]*$"


def amount_pattern(decimal: str) -> str:
    """The full-value pattern for one decimal separator (groups: number, used to normalise)."""
    group = _GROUP[decimal]
    dec = re.escape(decimal)
    number = rf"(?:[0-9]{{1,3}}(?:{group}[0-9]{{3}})+|[0-9]{{1,16}})(?:{dec}[0-9]{{1,2}})?"
    sign = r"[-+]?"
    return (rf"^\s*(?:\(\s*{CURRENCY}\s*{number}\s*{CURRENCY}\s*\)"
            rf"|{sign}\s*{CURRENCY}\s*{sign}\s*{number}\s*{CURRENCY}\s*-?)\s*$")


def amount_stats_sql(column: str) -> list[str]:
    q = _sql_str
    return [f"countIf(match({column}, {q(DOT_EVIDENCE)}))", f"countIf(match({column}, {q(COMMA_EVIDENCE)}))",
            f"countIf(match({column}, {q(AMBIGUOUS)}))"]


def decimal_separator(stats: list[list], names: list[str]) -> tuple[str, str]:
    """('.' or ',', evidence) over all amount columns of a file from `amount_stats_sql` results."""
    dot = sum(int(s[0]) for s in stats)
    comma = sum(int(s[1]) for s in stats)
    ambiguous = sum(int(s[2]) for s in stats)
    cols = ", ".join(repr(n) for n in names)
    if dot and comma:
        raise ValueError(f"amount columns {cols}: both '.' ({dot} value(s)) and ',' ({comma} value(s)) are used as "
                         f"decimal separators")
    if comma:
        return ",", f"decimal comma: {comma} value(s) end in ,dd"
    if dot:
        return ".", f"decimal point: {dot} value(s) end in .dd or group thousands with ','"
    if ambiguous:
        raise FormatUnclear(f"amount columns {cols}: {ambiguous} value(s) such as 1,234 or 1.234 could use either "
                            f"separator for decimals and no value shows which")
    return ".", "no separator used (whole amounts)"


def amount_sql(column: str, decimal: str) -> str:
    """A Nullable(Decimal(18, 2)) expression: NULL for a non-blank value that is not an amount, 0 for blank."""
    q = _sql_str
    c = f"trimBoth({column})"
    negative = f"(startsWith({c}, '(') OR match({c}, '^[^0-9]*-') OR endsWith({c}, '-'))"
    digits = f"replaceRegexpAll({c}, '[^0-9{re.escape(decimal)}]', '')"
    if decimal == ",":
        digits = f"replaceOne({digits}, ',', '.')"
    value = f"toDecimal64OrNull({digits}, 2)"
    signed = f"if({negative}, -{value}, {value})"
    return (f"if({c} = '', toDecimal64(0, 2), if(match({c}, {q(amount_pattern(decimal))}) AND "
            f"NOT (match({c}, '^[^0-9]*-') AND endsWith({c}, '-')), {signed}, NULL))")


def parse_amount(text: str, decimal: str = ".") -> Decimal | None:
    """The amount `amount_sql` reads from one value (Decimal('0') for blank; None when malformed)."""
    value = (text or "").strip()
    if not value:
        return Decimal(0)
    pattern = amount_pattern(decimal).replace(r"\x{00A0}", " ")
    if not re.match(pattern, value) or (re.match(r"^[^0-9]*-", value) and value.endswith("-")):
        return None
    negative = value.startswith("(") or bool(re.match(r"^[^0-9]*-", value)) or value.endswith("-")
    digits = re.sub(rf"[^0-9{re.escape(decimal)}]", "", value).replace(",", ".")
    try:
        number = Decimal(digits).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None
    return -number if negative else number


def _sql_str(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"

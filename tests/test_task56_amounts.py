"""Task 56 review leftover: amounts read by the parser and by Gemini agree by their number, not their text."""

from decimal import Decimal

from auditclue.facts import Fact
from auditclue.reader_llm import _same_value, amount_number, complement, value_key


def fact(value, *, kind="amount", source="parser", review=False):
    return Fact(document_id="doc-1", doc_kind="invoice", kind=kind, value=value, quote=f"Total {value}", locator="t",
                source=source, needs_review=review)


def test_amount_numbers():
    assert amount_number("1,200") == amount_number("1200.00") == amount_number("USD 1,200.00") == Decimal("1200")
    assert amount_number("not a number") is None
    assert value_key("amount", "1,200") == value_key("amount", "1200.00")
    assert value_key("field", "1,200") != value_key("field", "1200.00")  # only amounts are numbers


def test_same_value_and_complement_compare_amounts_numerically():
    assert _same_value(fact("1200.00"), fact("1,200", source="llm"))
    assert not _same_value(fact("1200.00"), fact("1,201", source="llm"))
    parser = [fact("1200.00")]
    assert complement(parser, [fact("1,200", source="llm")]) == parser  # the same amount is not added twice
    assert len(complement(parser, [fact("1,300", source="llm")])) == 2

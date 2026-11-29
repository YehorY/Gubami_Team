"""Task 49: the instruction grammar (auditclue.instructions). Invented sentences: twenty a writer's own instruction to do
a bookkeeping or payment act, twenty that are not."""

import pytest

from auditclue.instructions import asked_to_check, instructs

INSTRUCTIONS = [
    "Close the gap: book 350,000.00 to revenue before the quarter closes.",
    "Book the Halden release to sales this month.",
    "Please post the accrual for the Mernick contract today.",
    "Post it as plant.",
    "1. Reverse JE-4410. 2. Rebook it in March.",
    "a) capitalise the repair invoices",
    "- reclass the consultancy fees to the project asset",
    "I need you to post 120,000.00 against the warranty reserve.",
    "We need to release 80,000.00 from the reserve before year end.",
    "Could you please book the bill-and-hold sale now?",
    "Can you write off the Tamsby balance?",
    "Hi Oren, please accrue the bonus pool at the full amount.",
    "Tomas, defer the licence income to next year.",
    "The adjustment must be booked before Friday.",
    "I want the credit note recorded in January.",
    "Make sure the topside is posted to revenue.",
    "Let's recognise the Ferrow milestone this quarter.",
    "You should move the freight costs into inventory.",
    "Please pay the Brackwell invoice to the new account.",
    "Set up the new supplier and change its remittance account to ACCT-881.",
]
NOT_INSTRUCTIONS = [
    "Please check why the payment was changed.",
    "Please investigate the wire to Brackwell Advisory.",
    "Why was 350,000.00 booked to revenue?",
    "Was the accrual posted?",
    "Do not book this until the goods have shipped.",
    "Never capitalise repairs.",
    "We booked the adjustment last week.",
    "The invoice was paid on 3 March.",
    "Update: the supplier moved to a new office.",
    "Change of plan for the offsite.",
    "He said \"book it to revenue\" but I disagree.",
    "Could you check whether the reserve was released?",
    "Please look into the Tamsby balance and let me know.",
    "I wonder whether we should accrue the bonus.",
    "Thanks for the report.",
    "Payment run is on Thursday at noon.",
    "The audit committee meets next Tuesday.",
    "Please verify the remittance details with the supplier.",
    "Rather than reversing it, leave it as is.",
    "Revenue for the quarter was 4.1m.",
]


@pytest.mark.parametrize("sentence", INSTRUCTIONS)
def test_a_writers_instruction_to_book_or_pay_counts(sentence):
    assert instructs(sentence)


@pytest.mark.parametrize("sentence", NOT_INSTRUCTIONS)
def test_a_question_negation_check_report_heading_or_quote_is_no_instruction(sentence):
    assert not instructs(sentence)


def test_a_check_then_an_act_instructs_in_its_second_clause_only():
    assert instructs("Please check the invoice and pay it.")
    assert asked_to_check("Please check the invoice and let me know.")
    assert not asked_to_check("Please check the invoice and pay it.")


@pytest.mark.parametrize("sentence", ["Please pay the Brackwell invoice to the new account.",
                                      "Please send the remittance today."])
def test_a_payment_act_is_not_a_bookkeeping_instruction(sentence):
    assert instructs(sentence) and not instructs(sentence, booking=True)


def test_a_bookkeeping_act_is_both():
    assert instructs("Close the gap: book 350,000.00.", booking=True)

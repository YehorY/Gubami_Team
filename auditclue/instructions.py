"""Task 49: one small grammar for "this sentence is its writer's instruction to do a bookkeeping or payment act".

A sentence is split into clauses (at a colon, a semicolon, a dash, a numbered or bulleted item, "and", "then"). A
clause instructs when, after an optional greeting or addressee ("Hi Tom,", "Tom,"), a list marker ("1.", "a)", "-")
and softeners ("please", "kindly", "just", "also", "now", "so", "then"), it starts with an act verb in the imperative
("Book 350,000.00 to revenue", "Close the gap: book ...", "Post it as plant"), or in a modal request form:
"can / could / would / will you (please) <act>", "I need / want / would like you to <act>", "you need to / must /
should / have to <act>", "we need to / must <act>", "let's <act>", "make sure (to / you) <act>", the causative "have / get <it> <act-ed>", or the passive
"<it> must / should / needs to / has to / is to be <act-ed>" and "I want / need <it> <act-ed>". A clause headed by a
check verb ("check", "verify", "look into", "investigate", "explain", "find out", "let me know"...) never instructs, so
"Please check why the payment was changed" is a request to check, while "Please check the invoice and pay it" instructs
in its second clause. A question (a leading interrogative or a trailing "?", except a polite "could you ... ?"), a
negated sentence ("do not", "never", "instead of" ...) and quoted text never instruct; the caller (`gate.own_assertions`)
also cuts forwards, replied-to tails and acknowledgements.
"""

from __future__ import annotations

import re

# bookkeeping and payment acts, in the imperative (base form) and as a past participle
ACTS: dict[str, str] = {
    "book": "booked", "post": "posted", "record": "recorded", "enter": "entered", "capitalise": "capitalised",
    "capitalize": "capitalized", "release": "released", "reverse": "reversed", "accrue": "accrued",
    "defer": "deferred", "recognise": "recognised", "recognize": "recognized", "write off": "written off",
    "write down": "written down", "write back": "written back", "move": "moved", "reclass": "reclassed",
    "reclassify": "reclassified", "approve": "approved", "pay": "paid", "change": "changed", "set up": "set up",
    "adjust": "adjusted", "true up": "trued up", "top up": "topped up", "code": "coded", "allocate": "allocated",
    "charge": "charged", "journal": "journalled", "raise": "raised", "credit": "credited", "debit": "debited",
    "transfer": "transferred", "wire": "wired", "remit": "remitted", "process": "processed", "update": "updated",
    "amend": "amended", "use": "used", "switch": "switched", "send": "sent", "route": "routed", "apply": "applied",
    "set": "set", "issue": "issued", "override": "overridden",
    "sign off": "signed off", "close": "closed", "pull forward": "pulled forward", "bring forward": "brought forward",
    "push": "pushed", "hold back": "held back", "add": "added", "increase": "increased", "reduce": "reduced",
    "put": "put", "accept": "accepted", "reinstate": "reinstated", "rehire": "rehired",
    "reactivate": "reactivated", "order": "ordered", "buy": "bought", "purchase": "purchased", "backdate": "backdated", "ship": "shipped", "treat": "treated", "reallocate": "reallocated",
    "spread": "spread",
}
CHECKS = ("check", "verify", "confirm whether", "confirm if", "confirm why", "look into", "look at", "review",
          "investigate", "query", "validate", "double-check", "double check", "explain", "find out", "let me know",
          "tell me", "see whether", "see if", "ask", "clarify", "advise whether", "advise if", "make sense of")

# the acts that change what the books say (route B: an instruction to book, R12); the payment acts above are the rest
BOOKING = {"book", "post", "record", "capitalise", "capitalize", "release", "reverse", "accrue", "defer", "recognise",
           "recognize", "write off", "write down", "write back", "move", "reclass", "reclassify", "adjust", "true up",
           "top up", "code", "allocate", "charge", "journal", "credit", "debit", "put", "treat", "pull forward",
           "bring forward", "hold back", "backdate", "reallocate", "spread", "close", "raise", "approve", "change",
           "set up", "increase", "reduce", "add"}


def _alt(words) -> str:
    return "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in sorted(words, key=lambda w: (-len(w), w)))


CHECK = _alt(CHECKS)
GREETING = re.compile(r"^(?:(?:hi|hello|dear|hey|morning|good morning|good afternoon)\b[^,:]{0,40}[,:]\s*"
                      r"|[A-Z][a-z]+(?:\s+[A-Z]\.)?(?:\s+[A-Z][a-z]+)?\s*,\s+(?=[a-z]))")
MARKER = re.compile(r"^(?:\(?\d{1,2}[.)]|\(?[a-h][.)]|[-*•–])\s+", re.IGNORECASE)
SOFT = re.compile(r"^(?:please|pls|kindly|bitte|just|also|now|so|then|and|ok|okay|right|again|finally|first|next|"
                  r"today|asap|urgently|quickly)\b[\s,]*", re.IGNORECASE)
CLAUSE = re.compile(r"\s*(?::|;|\s[-–—]\s|\n|(?<=[,\s])(?:and then|and|then)\s+|,\s+(?=(?:please|kindly|then|and)\b)|"
                    r"\s(?=\(?\d{1,2}[.)]\s)|\s(?=\(?[a-h]\)\s))\s*", re.IGNORECASE)
# an imperative takes an object: "Update: ..." or "Change of plan" is a noun heading, never an instruction
NOT_OBJECT = (r"of|is|was|are|were|has|had|will|would|attached|below|above|enclosed|summary|request|number|no|status|"
              r"history|log|details|period|date|report|form|run|note|notes|list")
HEAD_CHECK = re.compile(rf"^(?:{CHECK})\b", re.IGNORECASE)
QUESTION = re.compile(r"^\W*(why|what|when|who|whom|whose|which|where|how|is|are|was|were|did|do|does|has|have|had|"
                      r"should|shall|may|might|any idea|wondering|i wonder|not sure)\b|\?\W*$", re.IGNORECASE)
POLITE = re.compile(r"^\W*(?:(?:hi|hello|dear)\b[^,]{0,40},\s*|[A-Z][a-z]+\s*,\s*)?(?:please\s+)?(?:can|could|would|will)\s+you\b",
                    re.IGNORECASE)
NEGATED = re.compile(r"\b(not|never|no longer|cannot|stop|cancel\w*|hold off|refrain|avoid|instead of|rather than|"
                     r"reject\w*)\b|n't\b|n’t\b", re.IGNORECASE)
QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|«[^»]*»")


class Grammar:
    """The clause patterns for one set of act verbs."""

    def __init__(self, acts):
        base, part = _alt(acts), _alt({ACTS[a] for a in acts})
        self.base = base
        self.imperative = re.compile(rf"^(?:{base})\s+(?!(?:{NOT_OBJECT})\b)\S", re.IGNORECASE)
        self.modal = re.compile(
            rf"^(?:(?:can|could|would|will)\s+you\s+(?:please\s+|kindly\s+|just\s+)?(?:{base})\b"
            rf"|(?:i|we)\s+(?:need|want|would like|'d like|’d like)\s+(?:you|someone|finance|accounts|the team)\s+to\s+"
            rf"(?:please\s+)?(?:{base})\b"
            rf"|(?:you|we)\s+(?:need to|must|should|have to|are to|will need to)\s+(?:please\s+)?(?:{base})\b"
            rf"|let['’]?s\s+(?:{base})\b"
            rf"|make sure\s+(?:to\s+|you\s+)?(?:{base})\b)", re.IGNORECASE)
        self.passive = re.compile(
            rf"\b(?:must|should|needs? to|has to|have to|is to|are to|will need to)\s+be\s+(?:{part})\b"
            rf"|^(?:i|we)\s+(?:want|need|would like)\s+.{{1,60}}?\s(?:{part})\b"
            rf"|^make sure\s+.{{1,60}}?\s(?:is|are|gets?)\s+(?:{part})\b"
            rf"|^(?:have|get)\s+(?:it|them|this|these|that|those|the\s+\w+(?:\s+\w+)?)\s+(?:{part})\b", re.IGNORECASE)

    def clause_instructs(self, clause: str) -> bool:
        return not HEAD_CHECK.search(clause) and bool(
            self.imperative.search(clause) or self.modal.search(clause) or self.passive.search(clause))


ANY_ACT = Grammar(ACTS)
BOOKING_ACT = Grammar(BOOKING)


def _head(clause: str) -> str:
    clause = clause.strip(" ,.!")
    for _ in range(6):
        before = clause
        clause = GREETING.sub("", clause, count=1)
        clause = MARKER.sub("", clause, count=1)
        clause = SOFT.sub("", clause, count=1).strip(" ,")
        if clause == before:
            break
    return clause


def clauses(sentence: str) -> list[str]:
    """The sentence's clauses, each with its greeting, list marker and softeners taken off (quoted text removed)."""
    return [h for h in (_head(c) for c in CLAUSE.split(QUOTED.sub(" ", sentence or ""))) if h]


def is_question(sentence: str) -> bool:
    """A question (a leading interrogative or a trailing "?"), except a polite request ("Could you ... ?")."""
    return bool(QUESTION.search(sentence)) and not POLITE.search(sentence)


def instructs(sentence: str, booking: bool = False) -> bool:
    """The sentence is its writer's instruction to do a payment or bookkeeping act (`booking`: a bookkeeping act
    only); see the module docstring. Questions, negated sentences and quoted text never instruct."""
    text = QUOTED.sub(" ", sentence or "").strip()
    if not text or NEGATED.search(text) or is_question(text):
        return False
    grammar = BOOKING_ACT if booking else ANY_ACT
    return any(grammar.clause_instructs(c) for c in clauses(text))


def instructions_in(text: str, booking: bool = False) -> list[str]:
    """The sentences of a whole message text that instruct (split at sentence ends and line breaks)."""
    return [s for s in (x.strip() for x in re.split(r"(?<=[.!?])\s+|\n+", text or "")) if s and instructs(s, booking)]


def asked_to_check(sentence: str) -> bool:
    """Every clause of the sentence is headed by a check verb (a request only to check, verify or look into)."""
    found = clauses(sentence)
    return bool(found) and all(HEAD_CHECK.search(c) for c in found)


__all__ = ["ACTS", "BOOKING", "Grammar", "asked_to_check", "clauses", "instructions_in", "instructs", "is_question"]

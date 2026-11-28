# Fraud Investigation

An investigation tool for an auditor: it finds who is behind fraud, shows how serious each case is, and proves each accusation with evidence while requesting as few documents as possible. Terms follow the frontend contract v0.2.

## Language

### People and counterparties

**Auditor**:
The person who inspects the investigation, reviews each finding and decides whether it is sent as an accusation.
_Avoid_: User, investigator, analyst

**Person**:
An employee of the audited company. Only a person can be accused.
_Avoid_: Suspect, user, actor

**Subject**:
A counterparty or payee a hypothesis is about: a supplier, customer, employee, landlord or lender.
_Avoid_: Vendor, target, entity

**Role**:
How a person is tied to a subject's entries: preparer, approver, beneficiary or interested party. Preparing an entry is not responsibility on its own.
_Avoid_: Initiator, position

### The case

**Entry**:
One ledger entry, identified by its entry number and made of lines. It is the unit that documents are requested for and that accusations cite.
_Avoid_: Transaction, line, record

**Hypothesis**:
A suspicion that one subject is involved in one scheme, covering a set of entries. People are candidates on a hypothesis.
_Avoid_: Case, suspicion, alert

**Scheme**:
The kind of fraud a hypothesis is about, such as a phantom supplier or split purchases.
_Avoid_: Rule, pattern, type

**Evidence**:
A fact that supports or counters a hypothesis, with a reference to its source. Its source is the registry, the ledger history or a requested document, and its level runs from 1 to 4; only document evidence reaches level 4.
_Avoid_: Flag, proof, signal

**Evidence points**:
The capped sum of a hypothesis's evidence levels. It says how well supported the hypothesis is, not how serious.
_Avoid_: Guilt score, confidence, risk score

**Severity**:
How serious a hypothesis is: suspected exposure, verified loss, duration and number of flagged entries. Independent of evidence points.
_Avoid_: Risk, impact, priority

**Gap**:
Something the investigation could not check, such as a document that is not on file.

**Policy**:
A company rule the investigation measures entries against, with its value and where that value came from. A policy with an unknown value switches off every check that needs it.

### Requests and budget

**Request**:
One paid ask for the documents behind one to three entries, with the reason those entries were chosen.
_Avoid_: Sample, query, call

**Step**:
One request and everything it caused: the documents served, the comparisons, the state changes and the new ranking.
_Avoid_: Event, tick, iteration

**Budget**:
The number of entries the investigation may request documents for. It has a cap and a floor, the fewest units needed because every accusation must cite a requested document.
_Avoid_: Quota, credits

**Control request**:
A request for an unflagged entry, made to check what the rules might be missing.

### Outcome

**Finding**:
The claim that one person is responsible under one hypothesis, with the basis for their responsibility and the exact accusation text that would be sent.
_Avoid_: Result, suspect, case

**Verification**:
The automatic check that a finding's references, amounts, roles and evidence hold up. Only a finding that passes can be reviewed.

**Review**:
The auditor's decision to approve or reject a verified finding.
_Avoid_: Sign-off, confirmation

**Accusation**:
An approved finding sent to the organisers, citing entries and documents; its evidence is checked for correctness. A final accusation can be withdrawn.

**Profile**:
Which run this is: practice, where accusations are answered at once, or final, where the answer comes after the event.

**Run log**:
The ordered record of every decision the investigation made, from which a run can be replayed step by step.
_Avoid_: Audit log, history, feed

# Audit Gubami

**Forensic audit investigation where written rules decide, Gemini reads unstructured context, and a human signs with 2FA.**

Built at the **Big Berlin Hack** for the **Cortea** track · [Watch the 2-minute video](https://youtu.be/jeARMnoqs_4) *(practice dataset; the phone code is staged)* · [Live demo of the board](https://auditclue-two.vercel.app/) *(opens with sample data)*

| **0** innocents ready to accuse | **54 s** on **1.08M** real ledger lines | **6 / 6** practice culprits ready | **SHA-256 + SMS 2FA** |
|---|---|---|---|
| Practice (current rules) + 12 public-case benchmarks `(M, T)` | Free searches in embedded **ClickHouse (`chDB`)**, 9 s load, 0 units `(M)` | **4 / 6** ready, 2 held, 0 lost with the model unplugged `(M)` | Payload-locked approval via **Vonage Verify** |

*(M) measured on 29 Nov on a copy of this code, offline, without keys. (T) recorded team runs.*

In a real audit, accusing an innocent clerk costs far more than buying one extra record. Two easy designs go wrong: a scorer alone can flag innocent look-alikes from ledger patterns, and an agent left to roam the documents can spend the budget and change its mind between runs.

**Audit Gubami** splits the problem into two decoupled loops. When evidence is incomplete, the system refuses to guess—it names the missing document, records why bystanders are cleared, and leaves judgment to the auditor.

---

## Architecture: Fast Forecast, Slow Proof

```mermaid
flowchart TD
    subgraph Fast["FAST LOOP — Free Priority Forecast (0 metered units, 54 s on 1.08M rows)"]
        Raw["Ledger CSV + Company Registers (Aikido-hardened ingest)"] --> CH["ClickHouse chDB: 15 SQL finders + policy & delegation checks"]
        CH --> Rank["Selector: fixed request tiers, caps, one entry per open question"]
    end

    subgraph Slow["SLOW LOOP — Metered Evidence, Written Gate & Human Sign-Off"]
        Rank -- "1 targeted entry + written reason" --> PBC["Metered Document Fetch (lifetime unit ceiling)"]
        PBC --> Read["Parsers + Google Gemini: verbatim quotes & two-reader agreement"]
        Read --> Gate["Written 3-Element Gate: Contradiction + Own Benefit + Knowledge"]
        Gate -- "READY_FOR_REVIEW" --> Sign["Auditor Desk: Gemini cited brief + Gradium voice + Vonage SMS 2FA"]
    end

    Gate -- "Open gaps ask for the next record; dry searches pause" --> Rank
    Tavily["Tavily (PII-firewalled scheme research)"] -. "public fraud patterns only" .-> Sign
```

| | Search (fast loop) | Proof (slow loop) |
|---|---|---|
| **Works on** | the whole ledger and the free records | requested documents |
| **Cost** | 0 units | one unit per entry, under a lifetime ceiling |
| **On the Final ledger, 1,077,766 lines** | 9 s load + 54 s free scan `(M)` | depends on the documents requested |
| **Clerks and delegations** | a lead, never a verdict | cleared by a written rule, with the reason logged |
| **Can make someone ready to accuse** | no | only with all three elements |
| **Repeatability** | same ledger, same leads | identical output across five Python hash seeds `(T)` |

---

## Three Design Decisions That Put Precision First

### 1. Search and proof never share a threshold
Choosing *which record to buy next* is separated from deciding *who can be accused*. `gate.py` reads no search score.
- **Fixed order of requests:** two independent signals on one entry, then one strong signal, then a named gap in a case, then small budgeted sweeps. A search whose requests keep coming back empty is paused.
- **Safe to extend:** a new search, including one built on a neural network, is one `@finder`. A wrong lead can cost requests; it cannot make anyone ready. No such score is in the tool today.

### 2. A three-element written gate, with explicit clearance for look-alikes
Nobody reaches `READY_FOR_REVIEW` from ledger anomalies or model opinion. Primary documents tied to the scheme's entries must establish all three elements simultaneously:

| Element | What documents must prove | Concrete example |
|---|---|---|
| **Contradiction** | Primary paperwork disagrees with the ledger booking | Supplier invoice paid to an employee-linked bank account; expense claim exceeds its receipt |
| **Own benefit** | Personal or household gain tied to the person's own act | Changed remittance details, keyed an off-master payee, or owns an undisclosed vendor |
| **Knowledge** | Deliberate action rather than clerical processing | Arranged the setup, persisted after warning, or repeated across ≥ 3 entries |

Preparing an entry, approving it, holding an account someone else paid into, self-approving under a valid delegation, or a rounding gap within `max(2%, 1.00)` is **never enough**. Valid timely disclosures, delegations, and repayments block the accusation until answered; non-cash manipulation schemes stop at `STRONG_CANDIDATE` for human review.

### 3. Full traceability from conclusion back to raw row (no surprises inside)
Every number and state change can be audited backward. Before a single unit is spent, the plan writes down the open question and the document expected to settle it. Each statement of evidence cites its source document, and the accusation says how much was *not* examined. Bystanders (like the clerk who keyed a fraudulent voucher) appear explicitly on the case card as **not to blame**, with the rule that cleared them. Once an auditor approves a case, the SMS signature locks onto the payload's exact `SHA-256` fingerprint—if new evidence alters a single line, the fingerprint mismatches and sending is refused.

---

## How Each Partner Technology Fits In

None of the external models or services can accuse anyone. Each sits behind a hard code boundary:

- **[ClickHouse (`chDB`)](docs/tools/clickhouse.md) — Embedded analytical engine (Fast Loop & cross-checks).** Runs entirely in-process with no server or open port, keeping client books local. Ingests `107,930` practice lines in `3.7 s` (`233` journaled SQL queries in `7.25 s`) `(T)` and the `1,077,766` lines of the Final in `9 s` load + `54 s` across all 15 finders, peak memory 4.3 GB `(M)`.
- **[Google Gemini](docs/tools/gemini.md) — Unstructured document reader & cited case briefer.** Before the gate, Gemini extracts structured facts from messages, PDFs, and scans: every fact requires a verbatim quote verified in the source text, PDF person-facts require parser + Gemini agreement, and scans require two different models to agree (`85` calls across `76` cold-start docs, `0` failures `(T)`). After the gate, *"Brief me"* answers auditor questions using only document-cited, non-judgmental sentences (`labelled non-evidence`). An optional innocent-explanation check can only **hold a case back**.
- **[Vonage Verify](docs/tools/vonage.md) — Human-in-the-loop 2FA stamp.** Sends the live SMS verification code required to authorize an accusation batch, cryptographically bound to the `SHA-256` digest of the exact accusation text (`30` automated tests; real SMS in `--twofa vonage` mode).
- **[Tavily](docs/tools/tavily.md) — PII-firewalled fraud scheme research.** Grounds typology lookups and built our 12-company public-fraud benchmark (`137` cached queries) behind a strict outbound firewall (`check_query`) that blocks any company, employee, or counterparty name from leaving the machine.
- **[Gradium](docs/tools/gradium.md) — Voice briefing & spoken Q&A at the review desk.** Reads cited case briefings and operational alerts aloud and transcribes spoken reviewer questions (`auditclue/voice.py`, keys isolated server-side).
- **[Aikido + Security Tooling](docs/tools/security.md) — Hostile-input & repository hardening.** Company archives are treated as untrusted input (`records.zip` traversal/symlink/512 MiB bomb caps, 64 KiB header cap, constant-time bearer auth, secret scrubbing across logs and MCP). Security passes closed 1 critical ClickHouse backslash-escape SQL injection and brought `bandit` High (`10 → 0`), `semgrep p/default` (`9 → 0`), `pip-audit` (`0`), and `pnpm audit` (`0`) clean.

### Ablation: what happens when you unplug Gemini?

Re-run offline on the held practice documents with zero API keys `(M)`:

| Metric (practice dataset) | Written rules + Gemini reading | Written rules alone (no LLM) |
|---|---|---|
| Culprits ready to accuse | **6 of 6** | **4 of 6** |
| Held for human review with missing gap named | 0 | **2 of 6** |
| Culprits silently lost | 0 | 0 |
| Innocent people ready to accuse | **0** | **0** |

Five of the six payloads cite only entries from accusations the practice oracle marked correct; the sixth cites three more tied entries `(M)`.

---

## Known Limits & Honest Trade-Offs

- **Biased toward caution.** Seven early practice accusations were wrong before our rules reached their current shape (catching traps like passive account holders, structuring under limits without contradicting paperwork, and delegated period-end self-approvals). Because the gate prefers missing a culprit over naming an innocent employee, cashless schemes (`STRONG_CANDIDATE` max) and uncorroborated rings stay queued for a human.
- **Hidden links require a document trigger.** An employee-owned shell paid through a clean-looking ledger entry, or a clerk recording an approval in a manager's name, is caught only once a signal or budget slice requests that payee's file.
- **Cold-start unit cost varies by company.** Reaching all `6 of 6` on practice from an empty cache took `84` metered units in `8 min 17 s` `(T)` on rules shaped by that company. Across `12` unseen synthetic companies built from public fraud cases, budgeted runs surfaced `8 of 17` expected people and accused **nobody** wrongly `(T)` ([details](docs/TRAINING_RESULTS.md)).
- **Scope of loss.** Payload totals cover only ledger entries directly tied to proven records, not extrapolated company-wide exposure.

---

## Code Layout & Quickstart

Changes stay localized—searches, cross-checks, and gate rules fail independently and are backed by **65 test files** (including hostile inputs and multi-seed determinism checks):

| To modify | Where to touch | Current footprint |
|---|---|---|
| Free ledger anomaly search | `@finder` function in `auditclue/leads/` | 15 SQL searches |
| Order of requests | tiers in `auditclue/selector.py` | never enters the gate |
| Document cross-check | `@crosscheck` function in `auditclue/crosschecks/` | 27 comparisons |
| Proof standard / bystander clearance | `auditclue/gate.py` / `auditclue/gate_counters.py` | 2 self-contained files |

Requires Python 3.12 with [uv](https://docs.astral.sh/uv/) (plus Node & `pnpm` for the browser review board). Put keys in `.env`—never in git. The offline commands below need no model key and send nothing:

```bash
uv sync
uv run python -m auditclue.run ingest practice
uv run python -m auditclue.run leads practice          # free SQL searches in chDB
uv run python -m auditclue.run plan practice --n 30    # dry-run request forecast + written reasons
uv run python -m auditclue.run cases practice          # build case files & 3-element gate states
uv run python -m auditclue.run accuse practice         # preview accusation payloads (sends nothing)
```

Further reading: [Partner Tools & 15-Second Proofs](docs/TOOLS.md) · [How We Built & Tested It](docs/HOW_WE_BUILT_IT.md) · [Operating Guide](docs/OPERATING.md) · [Training Benchmark](docs/TRAINING_RESULTS.md) · [Security Review](docs/SECURITY_REVIEW.md) · [API Contract](API_CONTRACT.md).

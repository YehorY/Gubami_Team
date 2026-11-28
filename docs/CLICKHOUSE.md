# ClickHouse in Audit Clue

Audit Clue keeps each case in an embedded ClickHouse database (chDB, ClickHouse 25.8.2.1 in chDB 4.0.2). No
server runs: the database is a directory, `data/<dataset>/db/`, opened in process with `chdb.session.Session`.
Every free step of the investigation (lead finders, the people graph, part of the cross-checks) is SQL against
it. This page says what is stored, which code queries it, what it costs, and how to see that for yourself.

## What is stored

`auditclue/ingest.py` builds the database from the organisers' downloads:

| Table | Rows (practice) | Rows (1M synthetic) | What |
|---|---:|---:|---|
| `ledger_lines` | 107,930 | 1,079,300 | one row per ledger line |
| `entries` | 45,165 | 451,650 | one row per journal entry, aggregated from its lines |
| `staff`, `suppliers`, `customers`, `delegations`, `authority_matrix`, `disclosures`, `access_rights`, ... | 2 to 6,660 | 2 to 6,660 | one table per records CSV, every column `String` |

`ledger_lines` (MergeTree, `ORDER BY (entry_number, line)`) has typed columns: `line UInt32`,
`posting_date Date`, `debit`/`credit Decimal(18, 2)`, and `LowCardinality(String)` for the columns with few
distinct values (`source`, `account`, `status`, `company`, `company_code`). The raw CSV is read with the `file()`
table function and validated in one pass before anything is replaced: one `SELECT` counts, per numeric column,
the values that do not match the expected pattern (`countIf(... NOT match(...))`) and collects five samples
(`groupUniqArrayIf(5)`), so a malformed file stops the ingest with examples instead of loading zeros.

`entries` (MergeTree, `ORDER BY entry_number`) is built inside ClickHouse from the lines:

```sql
INSERT INTO entries SELECT entry_number, min(posting_date),
  toString(argMin(source, line)), argMin(document_number, line), argMin(memo, line),
  toDecimal64(sum(debit), 2), argMin(preparer_id, line), argMin(approver_id, line),
  arrayDistinct(arrayMap(t -> t.2, arraySort(groupArray((line, toString(account))))))
FROM ledger_lines GROUP BY entry_number
```

Record tables keep the file's row order; queries that need it ask for it explicitly with
`ORDER BY _part, _part_offset` (`auditclue/people.py`, `file_order`).

## Which code is SQL

- **Lead finders** (`auditclue/leads/*.py`): the selection of suspicious entries is SQL over `entries`,
  `ledger_lines` and the record tables; Python turns the result rows into leads with a strength and a summary.
  The expensive shared part (which entry names which supplier, which payment pays which invoice, which
  accounts an entry debits and credits) is computed once per run into `CREATE TEMPORARY TABLE ... ENGINE = Memory`
  tables (`auditclue/leads/__init__.py`, `_prepare`) that the finders then read.
- **People graph** (`auditclue/people.py`): staff, delegations, approval limits and disclosures.
- **Cross-checks** (`auditclue/crosschecks/base.py`, `periods.py`, `purchasing.py`): ledger lookups that
  verify what a document says (later references to an entry, entries naming an employee number after a leave
  date, flows per period).

Three queries as they are in the code:

**Which supplier an entry pays** (`party_cte` in `auditclue/leads/__init__.py`). Names and memos are normalised
in SQL; every memo is exploded into its word suffixes with `ARRAY JOIN`, equi-joined on the first word to the
supplier names, and kept only when exactly one supplier has the longest matching name:

```sql
cp_suffixes AS (
    SELECT entry_number, arrayStringConcat(arraySlice(words, i), ' ') AS suffix, words[i] AS first_word
    FROM (SELECT entry_number, splitByChar(' ', <normalised memo>) AS words FROM entries)
    ARRAY JOIN arrayEnumerate(words) AS i
),
cp_match AS (
    SELECT g.entry_number AS entry_number,
           groupUniqArray((length(s.norm), s.party_id, s.party_name)) AS cands,
           arrayMax(arrayMap(c -> tupleElement(c, 1), cands)) AS best_len,
           arrayFilter(c -> tupleElement(c, 1) = best_len, cands) AS best
    FROM cp_suffixes AS g
    INNER JOIN cp_parties AS s ON g.first_word = s.first_word
    WHERE startsWith(concat(g.suffix, ' '), concat(s.norm, ' '))
    GROUP BY g.entry_number
    HAVING length(arrayDistinct(arrayMap(c -> tupleElement(c, 2), best))) = 1
)
```

**Invoices split under an approver's limit** (`auditclue/leads/split_under_limit.py`). A window function
collects, per supplier and approver, the banded invoices within `WINDOW_DAYS` of each other:

```sql
windows AS (
    SELECT supplier_id, supplier_name, approver_id, lim, posting_date, entry_number,
           arraySort(x -> (x.2, x.1), groupArray((entry_number, toString(posting_date), amount,
                                                  preparer_id, approver_id)) OVER w) AS members,
           count() OVER w AS n, sum(amount) OVER w AS total
    FROM banded
    WINDOW w AS (PARTITION BY supplier_id, approver_id ORDER BY toUInt32(posting_date)
                 RANGE BETWEEN CURRENT ROW AND {WINDOW_DAYS} FOLLOWING)
)
```

A regular series (fixed instalments) is told apart from a split with array functions over the gaps between
banded dates: `arrayPopFront(arrayDifference(arraySort(groupArray(toInt64(toUInt32(posting_date))))))`.

**Payments made unusually fast** (`auditclue/leads/fast_payment.py`): exact medians per supplier and for the
company, compared per payment:

```sql
supplier_stats AS (
    SELECT supplier_id, medianExact(gap) AS supplier_median, count() AS supplier_payments
    FROM pay GROUP BY supplier_id
),
company AS (
    SELECT medianExact(gap) AS company_median, medianExact(amount) AS typical_amount,
           count() AS company_payments
    FROM pay
)
...
WHERE p.gap >= 0 AND p.gap < {FAST_RATIO} * least(s.supplier_median, c.company_median)
GROUP BY p.supplier_id
```

## Measured

Measured on 28 Nov on one laptop (8 cores) that was running other jobs at the same time, so wall-clock times
are noisy; the query times come from the query journal (below). "1M synthetic" is
`scripts/make_synthetic_ledger.py OUT --dataset practice --copies 9`: the practice company cloned nine
times with new entry numbers, parties, amounts and dates.

| | practice | 1M synthetic |
|---|---:|---:|
| ledger lines | 107,930 | 1,079,300 |
| `ledger_lines` on disk (compressed) | 3.2 MiB | 33.9 MiB |
| `entries` on disk (compressed) | 1.5 MiB | 15.4 MiB |
| ingest, wall clock | 11.0 s | 10.5 s |
| ingest, time inside ClickHouse (47–48 queries) | 7.7 s | 8.2 s |
| `leads`: queries | 166 | 166 |
| `leads`: time inside ClickHouse | 19.0 s | 39.9 s |
| `leads`: rows read from storage | 7.8 million | 73.0 million |
| `leads`: wall clock | 24–35 s | 6 min 12 s |

Ten times the ledger costs about twice the SQL time. At 1M lines most of the `leads` wall clock is
Python turning rows into leads, not ClickHouse. The most expensive SQL at 1M was the data identity check in
`auditclue/leads/books.py` (`_db_key`, a checksum over all lines, 48 calls, 5.6 s), then supplier matching for
source roles (4.7 s, one query).

## Why embedded

The ledger, the staff directory and the documents are the audited company's confidential data. They must not
leave the machine the auditor works on. chDB gives us ClickHouse's engine (columnar MergeTree storage,
vectorised aggregation, window and array functions, `file()` over a gzipped CSV) as a Python library: no
server to run or secure, no network port, nothing sent to a cloud service. The case database is a directory
next to the case files.

## How to see it

Every query the pipeline runs is appended to a journal, `data/<dataset>/state/clickhouse_queries.jsonl`, one
JSON line each: caller (module:function), SQL (whitespace-collapsed, cut at 2,000 characters), milliseconds,
result rows, rows and bytes read from storage (`auditclue/chlog.py`). The journal is a side file: the pipeline
never reads it and no export or fingerprint includes it, so results do not depend on it. If it cannot be
written the query still runs. `AUDIT_CLUE_QUERY_LOG=0` turns it off.

```
uv run python -m auditclue.run clickhouse practice
```

prints the ClickHouse version, every table with its row count and on-disk size (from `system.tables`), and the
journal's totals, the most expensive callers and the ten slowest queries.

The API server answers `GET /engine` (bearer token as for every route) with the same information as JSON
for the UI's "Powered by ClickHouse" panel; see "Engine panel" in `API_CONTRACT.md`. The server never opens
the database. chDB allows one process per database directory, and the pipeline holds it while it runs, so
the route reads the journal and a small stats file that `ingest` writes.

# Gubami_Team

## Pipeline (stages S0–S4, no paid requests)

```bash
uv run python -m auditclue.run pipeline practice     # S0 ingest, S1 normalize, S2 rules, S3 hypotheses, S4 ranking + dry-run plan
uv run python -m auditclue.run runs practice         # list run folders
uv run python -m auditclue.run show practice <run_id>
uv run python -m auditclue.run serve                 # read-only API on 127.0.0.1:8000 (/docs)
```

Each run writes `data/<dataset>/runs/<run_id>/`: `manifest.json`, one `S<n>.summary.json` per stage
(status, metrics, checks) and the tables a stage exports as Parquet.

- **Checks:** `error` = our processing is wrong, and the run stops at that stage.
  `warn` = the data is odd (unknown person ID, payroll employee not in the staff directory,
  counterparty not in the supplier or customer list). Warnings are recorded and are often signals.
- **Case config:** memo patterns live in `config/<dataset>.toml`, not in code. For the Final, copy
  `config/practice.toml` to `config/final.toml`, run S1, and fix the patterns of any source the
  summary reports below `min_parse_rate`. It lists the memos that did not parse.

# Lilium Bank — COBOL EOD batch & ops reconciliation

> Fictional bank, synthetic data only. LIL-FR-31 (COBOL batch),
> LIL-FR-13 (trial balance / reconciliation) and LIL-FR-27 (ops
> reports), built 28 Dec 2026, v0.5.0. Decision record:
> [ADR 0007](adr/0007-cobol-eod-batch-and-ops.md). File contract:
> [cobol/README.md](../cobol/README.md).

## What runs, honestly

The end-of-day batch is a real GnuCOBOL program,
`cobol/lileod01.cbl` (free format, structured divisions, file
sections, named paragraphs). The Python core writes a fixed-width
80-byte extract (header with business date/rate/fee/contra
accounts, one record per current/savings account with its derived
balance, trailer with count and signed balance sum), the batch
program computes postings + exceptions + a trial-balance report,
and the Python core validates and imports the postings file as
balanced journal entries. The COBOL program never touches the
database.

Where `cobc` (GnuCOBOL) and the source are available — the Docker
image and CI both install `gnucobol` — the batch compiles and
executes the real program. Where they are not, a Python simulation
of the identical file contract runs instead and is labelled as
such everywhere it surfaces: API `engine: "python-simulation"`,
`cobol_executed: false`, an `engine_label` stating COBOL was NOT
executed, the report's ENGINE line, the SCR-OPS-01 page, journal
narratives and the audit row. Postings files from the two engines
are byte-identical (asserted by test wherever `cobc` exists); the
report differs only in its ENGINE line. `LILIUM_EOD_ENGINE` selects
`auto` (default), `cobol` (error if unavailable — never a silent
simulation) or `simulate` (force the labelled simulation).
`LILIUM_COBOL_SOURCE` overrides source discovery.

## Business rules

- **Savings interest:** 2.50% per annum (250 bps), ACT/365 daily
  accrual — `balance × 250 / 10000 / 365` — Decimal half-up to
  whole minor units (COBOL: exact compute, +0.5, integer truncate;
  same result for positive balances). Open or frozen savings
  accounts with a positive derived balance; contra
  INT-INTEREST-EXPENSE. Lily Luu's seeded €10,000.00 savings earns
  €0.68 per EOD run. Sub-cent results round to zero and post
  nothing; **no fractional accrual is carried forward** — a real
  core accrues in a sub-ledger and capitalises periodically, Lilium
  posts whole cents daily and says so.
- **Monthly account fee:** €2.50 on current accounts, **only** when
  the business date is the last calendar day of its month; contra
  INT-FEE-INCOME, its own visible posting (BR-08). Frozen accounts
  are skipped with reason `FROZEN`; accounts whose balance +
  arranged overdraft is below the fee are skipped in full with
  reason `AM04` — never a partial fee, never a fee-driven negative
  beyond the arranged limit. Skips are stored as batch exceptions
  and surface in the reconciliation report. If EOD is not run on
  month-end, that month's fee is simply not charged (no
  back-charging; re-running an earlier date replays, see below).
- **Idempotency:** one run per business date, key
  `eod-<YYYY-MM-DD>`, UNIQUE-constrained in `batch_run`. Re-running
  a completed date returns the stored run with `replayed: true`
  (HTTP 200 vs 201) and posts nothing. Journal entries are
  value-dated to the business date, typed `eod_interest`/`eod_fee`.
- **Import safety:** the whole postings file is validated before
  anything posts (dates, kinds, positive amounts, known accounts,
  correct contra accounts, trailer counts/totals). Extract trailer
  mismatch → COBOL return code 8 / `BATCH_INPUT_INVALID`; output
  mismatch → `BATCH_OUTPUT_INVALID`. Whole file or nothing.

## Ops reconciliation (SCR-OPS-01)

Read-only, ops role, derived from the same postings as every other
balance. There is no cached balance (BR-01), so the report proves
the ledger against itself and against the transfer lifecycle:

- trial balance: net, total credits, total debits, journal-entry
  and posting counts, and any journal entry whose postings do not
  sum to zero (impossible via the service layer; checked anyway —
  a test injects one directly in the DB and expects detection);
- INT-SUSPENSE vs queued external transfers (must agree exactly),
  INT-SETTLEMENT vs settled external transfers, all internal
  accounts (equity, suspense, settlement, fee income, interest
  expense);
- queued-external ageing buckets `0-1`, `2-3`, `4-7`, `8-30`,
  `31+` days (creation date → as-of date) with the item list;
  items older than 7 days raise a `stale_queued_external` warning;
- transfers by state; held transfers (LIL-FR-17 not built — the
  list is honestly empty, not omitted);
- exceptions: unbalanced entries, suspense/settlement mismatches,
  stale queued items, balances below arranged overdraft, closed
  accounts with non-zero balance, fee skips from the latest batch;
- `healthy` is true only with zero exceptions and a balanced
  trial balance; the latest EOD run summary is embedded.

## API (ops role: `X-Demo-Actor: ops`; customer 403, anonymous 401)

| Method & path | Purpose |
| --- | --- |
| `POST /api/v1/ops/eod-batch` `{business_date}` | Run or replay EOD; 201 new, 200 replay |
| `GET /api/v1/ops/eod-batch/latest` | `{batch_run: <run>\|null}` |
| `GET /api/v1/ops/eod-batch/{business_date}` | Stored run (replayed view) or 404 |
| `GET /api/v1/reports/reconciliation?as_of=` | Full reconciliation (alias `/api/v1/ops/reconciliation`) |
| `GET /api/v1/reports/trial-balance?as_of=` | Trial-balance subset + internal accounts |
| `GET /ops` | SCR-OPS-01 console page (ops sign-on at `/login/ops`) |

Run object: `batch_run_id`, `business_date`, `idempotency_key`,
`status`, `replayed`, `engine`, `engine_label`, `cobol_executed`,
`month_end`, `interest_rate_bps`, `interest_rate_percent`,
`interest_basis`, `monthly_fee_minor`, `accounts_processed`,
`interest_posting_count`, `interest_total_minor`,
`fee_posting_count`, `fee_total_minor`, `fee_skipped_count`,
`postings_imported`, `items[]` (account, kind, amount, contra,
journal entry), `exceptions[]` (fee skips with reason codes),
`input_extract`, `output_postings`, `report_text`,
`trial_balance_minor`, `correlation_id`, `created_at`.

## Requirements trace

| Requirement | Where | Tests |
| --- | --- | --- |
| LIL-FR-31 COBOL batch, file contract | `cobol/lileod01.cbl`, `eod_batch.py` | `test_cobol_source_structure`, `test_fixed_width_contract_and_simulation_golden`, `test_cobol_compiles_runs_and_matches_simulation` (skips without cobc), trailer-refusal tests |
| Interest/fee rules, idempotency | `eod_batch.py` | `test_interest_maths_act365_half_up`, `test_eod_month_end_interest_and_fee`, `test_eod_non_month_end_interest_only`, `test_eod_fee_skipped_*`, `test_eod_idempotent_per_business_date` |
| LIL-FR-13 trial balance / reconciliation | `ops.py` | `test_reconciliation_healthy_on_seed`, `test_reconciliation_detects_unbalanced_entry` |
| LIL-FR-27 ops reports | `ops.py`, SCR-OPS-01 | `test_reconciliation_queued_ageing_and_stale_exception`, `test_ageing_bucket_boundaries`, `test_ops_api_auth_and_shapes`, `test_ops_page_renders_scr_ops_01` |
| Engine honesty | `eod_batch.run_engine` | `test_forced_cobol_without_compiler_errors_not_simulates`, `test_forced_simulation_is_labelled` |

## Honest scope

No holiday calendar (month-end is calendrical; business date is
caller-supplied, as with standing orders), no fractional interest
accrual sub-ledger, no tax withholding on interest, no fee
back-charging for missed month-ends, single-currency EUR, batch
runs are operator-triggered (no scheduler in the demo; a cron
calling the API is the production shape). Oracle target gains
`db/oracle/005_eod_batch_ops.sql` mirroring `batch_run` /
`batch_run_item` (documentation sketch, ADR 0003 pattern).

Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name,
logo and artwork are all rights reserved.

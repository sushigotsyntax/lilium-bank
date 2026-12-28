# COBOL end-of-day batch — LILEOD01 (LIL-FR-31)

Fictional bank, synthetic data only. Code MIT © 2026 Manvi Singh; the
Lilium Bank name/logo/artwork are all rights reserved.

`lileod01.cbl` is a real GnuCOBOL program (free format). It never
touches the database: the Python core writes a fixed-width extract,
this program computes the day's postings plus a trial-balance
report, and the Python core imports the postings file as balanced
journal entries. That file exchange is the integration seam, in the
spirit of legacy core-banking batch.

## Run it by hand

```bash
# Debian/Ubuntu: sudo apt-get install gnucobol   (provides cobc)
cobc -x -o lileod01 cobol/lileod01.cbl
LILIUM_EOD_INPUT=eod-input.dat \
LILIUM_EOD_POSTINGS=eod-postings.dat \
LILIUM_EOD_REPORT=eod-report.txt ./lileod01
echo $?   # 0 = postings safe to import; 8 = do not import
```

The Docker image and CI both install `gnucobol`, so the compiled
program is what runs there. Where `cobc` is unavailable the Python
core falls back to a simulation of this exact contract and labels it
as such in every surface (API `engine`/`engine_label`/
`cobol_executed`, report ENGINE line, UI, audit) — COBOL execution
is never faked. `LILIUM_EOD_ENGINE=cobol|simulate|auto` forces or
selects the engine; `cobol` with no compiler is an error, not a
silent simulation.

## File contract

All records are 80 bytes, line sequential, zero-padded numerics,
amounts in EUR minor units. Dates are `YYYYMMDD`.

### Input extract (Python → COBOL)

| Record | Layout |
| --- | --- |
| `H` header | `H` + business date (8) + savings rate bps (5) + monthly fee minor (9) + month-end flag `Y/N` (1) + interest-expense account id (10) + fee-income account id (10) + spaces (36) |
| `A` account | `A` + account id (10) + type `C`urrent/`S`avings (1) + status `O`pen/`F`rozen (1) + balance sign `+/-` (1) + balance abs minor (12) + overdraft limit minor (12) + account number (16, space-padded) + spaces (26) |
| `T` trailer | `T` + account record count (10) + balance-sum sign (1) + balance-sum abs minor (12) + spaces (56) |

Only current/savings accounts in `open`/`frozen` state are
extracted; balances are derived from postings at extract time.

### Output postings (COBOL → Python)

| Record | Layout |
| --- | --- |
| `P` posting | `P` + date (8) + account id (10) + contra account id (10) + kind `I`nterest/`F`ee (1) + amount minor (12, positive) + account number (16) + spaces (22) |
| `X` exception | `X` + date (8) + account id (10) + kind `F` (1) + reason code (8, space-padded: `AM04`, `FROZEN`) + attempted amount minor (12) + account number (16) + spaces (24) |
| `T` trailer | `T` + P+X record count (10) + interest total minor (12) + fee total minor (12) + skipped count (10) + spaces (35) |

Every `P` record is one balanced pair: interest credits the savings
account and debits INT-INTEREST-EXPENSE; a fee debits the current
account and credits INT-FEE-INCOME. The importer validates the
whole file (dates, kinds, positive amounts, known accounts, correct
contra accounts, trailer counts/totals) before posting anything —
a batch file is imported whole or not at all. A trailer mismatch in
either direction is a hard refusal (COBOL return code 8 /
`BATCH_INPUT_INVALID` / `BATCH_OUTPUT_INVALID`).

### Report

Human-readable lines: engine line (GNUCOBOL vs PYTHON-SIMULATION —
the one line that differs between engines), business date/rate/fee,
one line per posting/exception, counts and totals, the
trial-balance check (interest credits = expense debits, fee debits
= income credits, net 0), the input-trailer check, `END OF REPORT`.
Postings files from the two engines are byte-identical; a test
asserts this wherever `cobc` is installed.

## Business rules

- **Interest:** savings, open or frozen, positive balance: one day
  at the header rate (250 bps = 2.50% p.a.), ACT/365 —
  `balance × bps / 10000 / 365` — rounded half-up to whole minor
  units. Sub-cent results round to zero and post nothing; no
  fractional accrual is carried forward (documented simplification).
- **Monthly fee:** €2.50 (250 minor) on current accounts, only when
  the business date is the last calendar day of its month. Frozen →
  skipped (`FROZEN`); balance + arranged overdraft below the fee →
  skipped in full (`AM04`), never partial, never fee-driven negative
  beyond the arranged limit. If EOD is not run on month-end, that
  month's fee is not charged.
- **Idempotency** lives in the Python importer, keyed by business
  date (`eod-<YYYY-MM-DD>`, UNIQUE in `batch_run`): re-running a
  completed date replays the stored run and posts nothing.

Full module doc: [docs/eod-batch.md](../docs/eod-batch.md),
ADR [0007](../docs/adr/0007-cobol-eod-batch-and-ops.md).

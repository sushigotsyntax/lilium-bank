# ADR 0007 — COBOL EOD batch with a file contract, ops reconciliation

Status: accepted (28 Dec 2026). Code MIT © 2026 Manvi Singh (see
LICENSE); the Lilium Bank name/logo/artwork are all rights reserved.

## Context

LIL-FR-31 reserved a COBOL batch module "in the spirit of legacy
core banking", sequenced last so it integrates with a working core
(requirements A7: COBOL as decoration would be a gimmick; as a batch
module with a real file contract, error handling and reconciliation
it demonstrates legacy-integration understanding). LIL-FR-13/27
(trial-balance/reconciliation report, ops read-only reports) were
the remaining slice-3 scope. The two belong together: a batch that
posts money needs a reconciliation report that can prove it didn't
break the ledger.

Decisions needed: what the batch computes, how files cross the
Python/COBOL boundary, what happens where no COBOL compiler exists
(the free-tier demo host may not have one), and the interest/fee
rules (requirements §7/§8 left interest and fees open; the external
transfer fee already settled BR-08 in practice).

## Decision

- **Batch scope:** end-of-day interest accrual on savings accounts,
  monthly account fee on current accounts, trial-balance report.
  Standing-order execution stays in Python (slice 3); the COBOL
  program is the interest/fee/report step a legacy core would run
  after close of business.
- **File contract, not a database connection:** fixed-width 80-byte
  line-sequential records both ways (extract header/accounts/
  trailer; postings/exceptions/trailer), documented in
  cobol/README.md. The COBOL program (`cobol/lileod01.cbl`,
  GnuCOBOL free format) validates the extract trailer (count +
  signed balance sum) and returns 8 on mismatch; the Python
  importer validates the whole postings file before posting
  anything. Every posting record is a balanced pair against a
  contra internal account, so the batch cannot unbalance the
  ledger by construction — and reconciliation checks anyway.
- **Engine honesty:** where `cobc` and the source exist (Docker
  image and CI install `gnucobol`), the real program is compiled
  and executed. Elsewhere a Python simulation of the identical
  contract runs, labelled in the API (`engine`,
  `cobol_executed: false`, `engine_label`), the report ENGINE
  line, the UI, journal narratives and audit. Postings files are
  byte-identical between engines (test-asserted where cobc
  exists). `LILIUM_EOD_ENGINE=cobol` errors rather than simulate.
  COBOL execution is never faked — the same honesty pattern as
  "SEPA-style" and "Berlin Group-inspired".
- **Interest:** 2.50% p.a., ACT/365, one day per EOD run, half-up
  to whole minor units, contra INT-INTEREST-EXPENSE (new internal
  account, seeded idempotently so older databases gain it). No
  fractional accrual carry-forward: sub-cent days post nothing.
  Stated as a simplification wherever the rate is documented.
- **Fee:** €2.50 monthly on current accounts, month-end business
  dates only, contra INT-FEE-INCOME. Insufficient funds (balance +
  arranged overdraft < fee) or frozen → skipped in full with a
  reason code (`AM04`/`FROZEN`), stored as a batch exception.
  Never partial, never fee-driven negative beyond the arranged
  limit (BR-03). A missed month-end is not back-charged.
- **Idempotency:** one run per business date (`eod-<date>`,
  UNIQUE), replay returns the stored run and posts nothing —
  the standing-order per-period pattern applied to batch.
- **Reconciliation (LIL-FR-13/27):** read-only ops report
  (SCR-OPS-01 + API) proving trial balance zero with no
  unbalanced journal entries, INT-SUSPENSE = queued external
  total, INT-SETTLEMENT = settled external total, queued ageing
  buckets (0-1/2-3/4-7/8-30/31+ days), transfers by state, held
  items (honestly empty until LIL-FR-17), and an exceptions list
  including latest-batch fee skips. No cached balance exists
  (BR-01), so the report says that instead of pretending to
  reconcile a cache.

## Honest scope (not implemented, by design)

No scheduler (operator/API-triggered; cron calling the API is the
production shape), no holiday calendar, no interest tax
withholding or capitalisation cycle, no fee back-charging, EUR
only. The simulation fallback is a demo-host concession like the
SQLite adapter (ADR 0003), not a claim that Python is COBOL.

## Consequences

- The decided stack's COBOL element is real code with a contract,
  golden-file tests and a compile-and-run test in CI/Docker —
  and an honestly labelled simulation where no compiler exists.
- Interest and fees are visible ledger postings with contra
  accounts, so statements, AIS and reconciliation all see them
  with no special cases.
- Slice 3 is complete: standing orders, ops tooling and
  reconciliation all built. Remaining roadmap: cards, loans,
  direct debits.

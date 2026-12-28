# ADR 0007 — Python-native EOD batch with a file contract, ops reconciliation

Status: accepted (28 Dec 2026). Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

## Context

LIL-FR-31 reserved an end-of-day batch module. It was first built
with a legacy-language program and a labelled simulation fallback;
on 28 Dec 2026 Manvi decided to remove COBOL entirely (ADR 0001
amendment). The batch discipline — file contract, control totals,
idempotent business dates, reconciliation — was the valuable part,
so it stays, Python-native.

## Decision

- **File contract:** fixed-width 80-byte extract (header, account
  records, trailer with count + signed balance sum) → postings +
  exceptions + trial-balance report. Layouts and rules:
  docs/eod-batch.md. The whole postings file is validated before
  anything imports; trailer mismatch refuses the file.
- **Engine:** `eod_batch.compute_eod`, reported as
  `engine: "python"`. One engine, no fallback labelling.
- **Business rules:** savings interest 2.50% p.a. ACT/365 daily,
  Decimal half-up; €2.50 month-end current-account fee, skipped in
  full (AM04/FROZEN), never partial; one run per business date,
  replay posts nothing.
- **Ops reconciliation (LIL-FR-13/27):** SCR-OPS-01 proves trial
  balance, suspense = queued, settlement = settled, ageing and
  exceptions, read-only over the same postings.

## Consequences

- No legacy toolchain in dev, CI, Docker or the demo; the batch runs
  identically everywhere.
- The fixed-width contract keeps the batch step independently
  testable (golden files, trailer refusal) and replayable.

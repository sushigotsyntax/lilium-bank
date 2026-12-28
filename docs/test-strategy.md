# Lilium Bank — Test Strategy

> Fictional bank, synthetic data only. Testing is a headline feature of this
> portfolio, not an afterthought: the author tests banking systems for a
> living, and Lilium's evidence loop runs through QAlytics.

## 1. Principles

- **Requirements are testable or they are rewritten.** Every `LIL-FR-*` and
  business rule (BR-*) maps to at least one automated test; the mapping is
  a traceability CSV consumed by QAlytics, not a wiki page that rots.
- **Negative paths are first-class.** Insufficient funds, frozen accounts,
  idempotency conflicts, unbalanced entries, invalid IBANs, KYC-blocked
  onboarding: each is a named test, not an exploratory afterthought.
- **Money invariants get property-style tests.** Randomised transfer
  sequences must preserve: trial balance zero, no negative available balance
  without overdraft, statement equation holds.
- **Both database adapters, same contract.** The repository contract suite
  runs against Oracle (Docker) and SQLite (demo). Divergence is a defect
  (LIL-NFR-09).
- **No invented metrics.** Coverage and pass rates are reported from CI
  artefacts via QAlytics, never typed into a README by hand.

## 2. Layers

| Layer | What | Tooling shape |
| --- | --- | --- |
| Unit | Service-layer rules: limits, cut-offs, available balance, IBAN check digits, amount parsing | pytest, no DB, no HTTP |
| Repository contract | Posting integrity, derived balances, idempotency store, audit append-only | pytest against Oracle XE in Docker + SQLite |
| API | Endpoint contracts, error model, authn/z, ownership 404s, idempotency replay/conflict | pytest with in-process WSGI client (BankApiScope pattern) |
| Message validation | Generated pain/pacs/camt XML validated by MXscope; findings fail CI | MXscope CLI in CI |
| End-to-end | Lily Luu journeys: onboard → open account → internal transfer → external transfer → statement | pytest + seeded demo data; a small number, kept fast |
| Batch | COBOL EOD file contract: golden files, trailer-mismatch refusal, reconciliation totals; compile-and-run where cobc exists (CI/Docker), labelled simulation elsewhere | File-based tests in `tests/test_eod_ops.py` |

## 3. The QAlytics evidence loop

CI emits JUnit XML per layer plus `traceability.csv`
(`requirement_id, test_id, …`). QAlytics ingests both, plus a defects CSV
when defects exist, and produces the explainable release gate
(READY / CONDITIONAL / NOT READY with per-rule reasons). Rules of the loop:

- A slice release tag requires a QAlytics verdict of READY, or CONDITIONAL
  with the missing-evidence reason written into the release notes. Missing
  evidence is never dressed up as zero defects.
- Requirement coverage below 100% for the slice's `M` requirements blocks
  the slice exit criteria in [roadmap.md](roadmap.md).
- Run history (QAlytics v0.2.0) tracks regressions across slices: a
  previously passing requirement test turning red is a release blocker,
  not a shrug.

## 4. Test data

Synthetic only, seeded deterministically: Lily Luu (they/them), a second
fictional customer, checksum-valid fictional IBANs, BIC `LILMDEFFXXX`.
Seeds are code, reviewed like code, and resettable. No production-like data
dumps, ever — there is no production, and the habit matters.

## 5. Environments

Local Docker (Oracle XE + Redis + app) is the reference. CI runs unit, API
and SQLite contract tests on every push; Oracle contract tests run where
the CI environment can host Oracle XE, and any gap there is stated in the
release notes rather than hidden. The Sushi Labs demo is smoke-tested after
deploy (health, seeded login, one internal transfer, statement equation).

Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

# Lilium Bank — Roadmap

> Fictional bank, synthetic data only. Vertical slices: each slice is a
> working, demonstrable bank behaviour end to end, not a horizontal layer.
> A slice is done when its exit criteria are met and evidenced, not when
> the code merely exists.

## Slice 0 — Requirements and architecture (this document set)

**Scope:** requirements, architecture, data model, API sketch, test
strategy, ADRs 0001–0005, Oracle DDL sketch. No application code.

**Exit criteria**
- [x] Documents reviewed by the product owner; open decisions in
  requirements §8 answered or explicitly deferred.
- [ ] Repository created on GitHub (private) and documents pushed.

## Slice 1 — Foundation: customers, accounts, ledger, internal transfers

**Scope:** LIL-FR-01–03, 05–07, 09–12, 14–16; LIL-NFR-01–05, 09.
Bottle + Jinja2 UI, service layer, Oracle repository + SQLite demo adapter,
PL/SQL posting package, seeded Lily Luu, structured logging, audit log,
QAlytics evidence loop wired in CI.

**Exit criteria**
- Internal transfer works end to end in Docker/Oracle and in the demo
  adapter; postings balance; replay/conflict idempotency proven by tests.
- Trial balance zero on seed data; statement equation holds for seeded
  postings.
- Traceability covers 100% of slice-1 `M` requirements; QAlytics gate
  READY or CONDITIONAL-with-reason in release notes.
- Demo joins Sushi Labs labelled honestly (fictional, synthetic, SQLite
  adapter, reset policy stated).

## Slice 2 — External SEPA-style transfers and statements (built 28 Dec 2026)

**Scope:** LIL-FR-04, 08, 17–22, 25–26. Lifecycle with simulation hook,
suspense accounting, returns with reason codes, cut-offs, camt.053-flavoured
statement export, pacs.008-shaped message export validated by MXscope in CI.

**Exit criteria**
- Queued → settled and queued → returned paths both demonstrated with
  balanced postings at every step (suspense never left dangling).
- MXscope validates generated XML with zero findings under the SEPA profile.
- [x] Revisit repo public/private and licence (requirements §8.6): resolved
  28 Dec 2026 — code MIT, name/logo/artwork all rights reserved (ADR 0006).

## Slice 3 — Standing orders, ops tooling, reconciliation (built 28 Dec 2026)

**Scope:** LIL-FR-13, 23, 27. Batch execution with explicit failure/retry
policy, held-transfer release, audit search, trial-balance report.

**Exit criteria**
- [x] A standing order executes, fails for insufficient funds, and reports
  the failure with a reason — all three visible in UI, audit and logs.
  (Retry policy: next business day ×2, then period skipped; per-period
  idempotency key `so-<id>-<date>`; SCR-SO-01 in both UIs.)
- [x] Reconciliation report proves debits = credits on demand, with no
  unbalanced entries, suspense = queued and settlement = settled
  (no cache exists to compare — BR-01; SCR-OPS-01, v0.5.0).

## Later modules (order to be decided, ADR 0005)

1. **Open Banking module** (LIL-FR-30): **built 28 Dec 2026 (v0.4.0)** —
   TPP registry, OAuth2 scopes, consent/SCA lifecycle, AIS from ledger
   postings, PIS through the ledger with the €0.50 external fee,
   `/api/v1/open-banking` + `/v1` aliases; BankApiScope's client verified
   against it over HTTP. Berlin Group-inspired, not conformant; UK shape
   stays in BankApiScope. See docs/open-banking.md, ADR 0006.
2. **EOD batch module** (LIL-FR-31): **built 28 Dec 2026 (v0.5.0)** —
   Python-native EOD engine (savings interest ACT/365, month-end fee,
   trial-balance report) over a fixed-width file contract, golden-file
   tests. See docs/eod-batch.md, ADR 0007. (COBOL removed from the
   stack same day by Manvi's decision.)
3. **GBP accounts + FX conversion** (LIL-FR-32/33): **built
   28 Dec 2026 (v0.6.0)** — Manvi's pick over direct debits/cards/
   loans. Sort-code + GB IBAN accounts, deterministic demo mid
   EURGBP 0.8500 with 0.5% spread and no fee, per-currency balanced
   postings and trial balance. See ADR 0008.
4. **Cards** (LIL-FR-28): issuance, authorisation holds, clearing.
5. **Loans** (LIL-FR-29): disbursement, schedule, interest accrual —
   interest method decision required first.
6. **Direct debits** (LIL-FR-24): pain.008-shaped mandates, MXscope rules
   as validation reference.

Each later module gets its own requirements refinement and ADR before code,
following the slice-0 pattern. Nothing in this list is promised on a date;
the roadmap is an order of learning value, not a release calendar.

Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

# Lilium Bank

> **Fictional bank. Synthetic data only.** Lilium Bank is a portfolio and
> learning project by Manvi Singh. It is not a licensed bank, holds no real
> money, processes no real payments, and must never be connected to real
> customer data, real payment schemes, or production banking infrastructure.
> The BIC `LILMDEFFXXX` used in examples is fictional.

Lilium Bank is a deliberately engineered model of a small retail bank's core:
customers, accounts, a double-entry ledger, internal and SEPA-style external
transfers, and statements. It is the primary portfolio project in a
Technical Systems Analyst (Banking, Payments & FinTech) programme of work,
and it is designed to sit alongside three sibling tools:

- **MXscope** — validates ISO 20022 messages (pain/pacs/camt) against
  documented rulebooks. Lilium's statements and payment messages are shaped
  so MXscope can validate them.
- **BankApiScope** — tests PSD2 / Open Banking consent, SCA, AIS and PIS
  flows against a mock bank. Lilium is that fictional bank, and its Open
  Banking module now exposes Lilium itself through the same style of API —
  BankApiScope's client can drive Lilium by changing only the base URL
  (see [docs/open-banking.md](docs/open-banking.md)).
- **QAlytics** — turns test evidence (JUnit, defects, traceability) into an
  explainable release-readiness gate. Lilium's test runs feed QAlytics.

## Status

**Documentation first, then slices.** Requirements and architecture were
agreed before implementation began, in the same way a systems analyst
would work on a real core-banking change. Slices 1–3 (ledger, transfers,
statements, standing orders) and the Open Banking module (LIL-FR-30) are
built and tested — v0.6.0, 120 tests. See "Slices 1–3", "Open Banking
module" and "EOD batch + ops reconciliation" below.

## Documentation map

| Document | What it settles |
| --- | --- |
| [docs/requirements.md](docs/requirements.md) | Vision, actors, functional requirements (`LIL-FR-*`), non-functional requirements, business rules, explicit out-of-scope |
| [docs/architecture.md](docs/architecture.md) | Decided stack, components, sequence diagrams, deployment shapes, integration points, trade-offs |
| [docs/data-model.md](docs/data-model.md) | ERD, tables, constraints, PL/SQL package outline |
| [docs/api-spec.md](docs/api-spec.md) | REST endpoint sketch, error model, correlation IDs, idempotency contract |
| [docs/test-strategy.md](docs/test-strategy.md) | Test layers, traceability, the QAlytics evidence loop |
| [docs/roadmap.md](docs/roadmap.md) | Vertical slices in order, each with exit criteria |
| [docs/open-banking.md](docs/open-banking.md) | Open Banking module: TPP registry, consent/SCA, AIS/PIS endpoints, requirements trace, BankApiScope compatibility, honest scope |
| [docs/eod-batch.md](docs/eod-batch.md) | Python-native EOD batch + ops reconciliation: file contract, interest/fee rules, SCR-OPS-01 |
| [docs/adr/](docs/adr/) | Architecture decision records 0001–0007 |
| [db/oracle/001_schema.sql](db/oracle/001_schema.sql) | Oracle DDL sketch (documentation, not yet applied anywhere) |

## Decided stack (not casually replaceable)

Python, Bottle, Jinja2, HTML/CSS/JavaScript, Apache + mod_wsgi,
Oracle Database + PL/SQL, Redis, REST APIs, Docker, structured JSON
logging. (COBOL was removed from the decided stack on 28 Dec 2026 by
Manvi's decision; the EOD batch is Python-native.) Rationale and trade-offs:
[ADR 0001](docs/adr/0001-decided-stack.md).

One honest sequencing note: the target database is Oracle. A future public
demo in Sushi Labs cannot run Oracle on a free tier, so the demo will use a
small SQLite adapter behind the same repository interface. That adapter is a
demo concession, documented in
[ADR 0003](docs/adr/0003-oracle-first-with-demo-adapter.md), not a change of
target architecture.

## Engineering standards

- Nothing vibe-coded: deliberate architecture, separation of concerns,
  documented decisions, error handling, meaningful tests.
- Money is never a float. Amounts are integer minor units in storage and
  `Decimal` at the edges.
- Balances are derived from ledger postings, never mutated directly.
- Synthetic data only. The example customer is **Lily Luu** (they/them).
- Honest scope: where Lilium imitates a standard (SEPA, camt.053, PSD2), it
  says "inspired by / flavoured", never "conformant" or "certified".

## Licence

MIT — see [LICENSE](LICENSE).

The Lilium Bank name, logo and artwork are © 2026 Manvi Singh, all rights
reserved; the MIT licence covers the code, not the marks. (Same split as
QAlytics, MXscope and BankApiScope.)

## Slices 1–3 + Open Banking — run it (28 Dec 2026)

Foundation + external-transfer core: customers/KYC-lite, accounts
(DE IBAN, BIC `LILMDEFFXXX`), double-entry ledger with derived balances,
internal transfers, SEPA-style external transfers (queued → settled/returned,
visible €0.50 fee posting), idempotency, audit log, correlation IDs,
REST `/api/v1`, Jinja UI. SQLite demo adapter; Oracle DDL/PL/SQL in
`db/oracle/` is the target (ADR 0003). Demo reset button in UI +
`POST /api/v1/demo/reset` — ops login required in this standalone app,
since reset wipes and reseeds all demo data; hosted demo also resets
nightly. Defaults approved 28 Dec 2026: no overdraft by default; an
arranged overdraft (ops-granted only, capped at €5,000) is the explicit
exception. Customers open accounts only for themselves, debit only
their own accounts (enforced in the service layer, so web form, API and
wrappers share the check), read only transfers on accounts they hold
(debtor or creditor side; an unrelated customer gets the same 404 as a
missing transfer, so IDs cannot be probed), and settle/return/reverse
are ops actions.
Transfers post atomically — ownership, idempotency, balance check,
journal, fee, transfer row and audit in one `BEGIN IMMEDIATE`
transaction — so concurrent transfers cannot overspend. Money is
integer minor units or an exact decimal string, never a float, on
every surface including the web forms (dot-decimal only: "1,50" is
rejected with a validation message, never a 500). EUR first (GBP + FX
in slice 6, below), statements before standing orders.

Slice 2 (28 Dec 2026) adds statements (LIL-FR-25/26): per account/period
OPBD, entries with running balance and counterparty where known, credits/
debits totals, CLBD and a balance proof (CLBD = OPBD + credits - debits),
plus a camt.053.001.08-flavoured XML export
(`GET /api/v1/accounts/{id}/statement.xml`, UI at `/statements`) that the
test suite validates with MXscope under the SEPA and generic profiles —
zero findings. Honest scope: a documented camt.053 subset, MXscope-
validated, not scheme-certified.

Slice 3 (28 Dec 2026) adds standing orders (LIL-FR-23): create/amend/cancel
(internal or external creditor, weekly/monthly with month-end clamping —
31 Jan → 28 Feb → 31 Mar), a business-date-driven batch (`run-due`, demo
clock can be advanced; ops/system actor only, enforced in the service
layer — a customer actor is refused 403 and nothing executes), and
execution history. Each execution is a normal
transfer through the ledger (external orders pay the €0.50 fee), idempotent
per period so re-running the batch never double-pays. Retry policy is
explicit: insufficient funds (AM04) retries on the next business day, up to
2 retries, then the period is recorded as skipped and the schedule moves
on. Lily's €850 monthly rent to Lilium Lettings is seeded due today.
UI at `/standing-orders` (SCR-SO-01).

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[test]"
.venv/bin/pytest -q
PYTHONPATH=src .venv/bin/python -m lilium_bank.app   # http://localhost:8080
# or: docker compose up --build
```

Demo login: "Demo login as Lily Luu" (synthetic). Core API demo actors
via `X-Demo-Actor: lily|ops` header — labelled demo auth. Open Banking
TPP auth is OAuth2 client-credentials (below).

## Open Banking module (LIL-FR-30, v0.4.0)

Berlin Group NextGenPSD2-*inspired* AIS/PIS channel over Lilium's real
(synthetic) ledger — not a mock seed and not a conformance claim. TPP
registry with seeded demo TPPs, OAuth2 client-credentials scopes
(`ais`/`pis`/`cbpii`), consent lifecycle
`received → valid / rejected / expired / terminatedByTpp` (with
`frequencyPerDay` enforced: that many AIS accesses per consent per UTC
calendar day, then `429 ACCESS_EXCEEDED`) with an SCA
approve/deny simulation hook, AIS accounts/balances/transactions derived
from ledger postings, and PIS payment initiation that posts through the
ledger on SCA approval (external creditor: visible €0.50 fee, queued like
a core transfer; Lilium creditor: internal, no fee; insufficient funds
incl. fee: `RJCT`/`AM04`, nothing posts). Idempotency-Key replay/conflict,
Berlin-style `tppMessages` errors, correlation IDs
(`X-Correlation-ID`/`X-Request-ID`), structured logs, audit rows.

Endpoints under `/api/v1/open-banking/...`, with `/v1/...` +
`/oauth2/token` aliases matching BankApiScope's mock-ASPSP paths.
Seeded TPPs (synthetic secrets, same as BankApiScope's mock, published
on purpose): `tpp-ais-demo`/`ais-demo-secret`,
`tpp-pis-demo`/`pis-demo-secret`, `tpp-full-demo`/`full-demo-secret`.

Honest scope: no mTLS, no eIDAS QWAC/QSEAL, no request signing, no real
SCA device or PSU redirect — see [docs/open-banking.md](docs/open-banking.md)
and [ADR 0006](docs/adr/0006-open-banking-module.md).

## EOD batch + ops reconciliation (LIL-FR-31/13/27, v0.5.0)

Python-native end-of-day batch: the core writes a fixed-width
80-byte extract (accounts, derived balances, rate, fee, business
date), the batch engine computes postings + a trial-balance
report over that extract, and the core validates and imports them
as balanced journal entries. Savings interest 2.50% p.a.
ACT/365 daily (Lily's €10,000 earns €0.68/day), €2.50 monthly fee
on current accounts on month-end business dates only — insufficient
funds or frozen accounts are skipped in full with a reason code,
never partially charged. One run per business date; re-running
replays the stored run and posts nothing.

The fixed-width extract/postings contract keeps the batch step
independently testable and replayable; the API reports
`engine: "python"`.

Ops reconciliation (SCR-OPS-01 at `/ops`, ops sign-on): trial
balance with unbalanced-entry detection, INT-SUSPENSE vs queued
external transfers, INT-SETTLEMENT vs settled, queued ageing
buckets (0-1/2-3/4-7/8-30/31+ days), transfers by state, held
items, exceptions. API: `POST /api/v1/ops/eod-batch`,
`GET /api/v1/ops/eod-batch/latest`,
`GET /api/v1/reports/reconciliation`,
`GET /api/v1/reports/trial-balance` (ops role). Detail:
[docs/eod-batch.md](docs/eod-batch.md),
[ADR 0007](docs/adr/0007-eod-batch-and-ops.md).

## GBP accounts + FX conversion (LIL-FR-32/33, v0.6.0)

Multi-currency ledger: Lily also holds a GBP current account
(fictional sort code `12-34-56`, 8-digit account number, GB IBAN,
£1,200 seeded) beside her EUR current/savings. FX conversion
between own EUR/GBP accounts at a **deterministic demo mid rate
EURGBP 0.8500 with a 0.5% spread and no separate fee** — synthetic
rates, labelled not market data in API, UI and audit. Quote first
(`GET /api/v1/fx/quote`), then convert
(`POST /api/v1/transfers/fx`, Idempotency-Key required); the
response shows mid/customer rate, spread and converted amount.
Postings balance **per currency** (FX position + spread-income
internal accounts; spread = mid value − converted, half-up minor
units, rounding residual in spread income), and reconciliation
reports the trial balance per currency — a EUR surplus can never
hide a GBP hole. Guards: internal transfers and standing orders
are same-currency only; external payments and Open Banking PIS
stay EUR-only and refuse GBP clearly (AIS lists the GBP account
with GBP balances); EOD interest/fee remain EUR products. Detail:
[ADR 0008](docs/adr/0008-gbp-accounts-and-fx.md). 120 tests total
(20 GBP/FX in `tests/test_fx_gbp.py`, 16 EOD/ops, 46 code-review
regressions in `tests/test_review_fixes.py`; the MXscope validation
test runs where the sibling repo is present and skips cleanly
elsewhere).

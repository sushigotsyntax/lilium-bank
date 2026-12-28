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
built and tested — v0.5.0, 58 tests. See "Slices 1–3", "Open Banking
module" and "COBOL EOD batch + ops reconciliation" below.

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
| [docs/eod-batch.md](docs/eod-batch.md) | COBOL EOD batch + ops reconciliation: file contract, interest/fee rules, engine honesty, SCR-OPS-01 |
| [cobol/README.md](cobol/README.md) | LILEOD01 fixed-width file contract (extract/postings/report layouts) |
| [docs/adr/](docs/adr/) | Architecture decision records 0001–0007 |
| [db/oracle/001_schema.sql](db/oracle/001_schema.sql) | Oracle DDL sketch (documentation, not yet applied anywhere) |

## Decided stack (not casually replaceable)

Python, Bottle, Jinja2, HTML/CSS/JavaScript, Apache + mod_wsgi,
Oracle Database + PL/SQL, Redis, REST APIs, Docker, COBOL (GnuCOBOL EOD
batch module), structured JSON logging. Rationale and trade-offs:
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
`POST /api/v1/demo/reset`; hosted demo also resets nightly.
Defaults approved 28 Dec 2026: no overdraft by default (arranged limit
field exists), EUR only, statements before standing orders.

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
clock can be advanced), and execution history. Each execution is a normal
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
`received → valid / rejected / expired / terminatedByTpp` with an SCA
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

## COBOL EOD batch + ops reconciliation (LIL-FR-31/13/27, v0.5.0)

End-of-day batch as a real GnuCOBOL program (`cobol/lileod01.cbl`):
the Python core writes a fixed-width 80-byte extract (accounts,
derived balances, rate, fee, business date), COBOL computes
postings + a trial-balance report, Python validates and imports
them as balanced journal entries. Savings interest 2.50% p.a.
ACT/365 daily (Lily's €10,000 earns €0.68/day), €2.50 monthly fee
on current accounts on month-end business dates only — insufficient
funds or frozen accounts are skipped in full with a reason code,
never partially charged. One run per business date; re-running
replays the stored run and posts nothing.

Engine honesty: the Docker image and CI install `gnucobol`, so the
compiled COBOL program is what runs there (compile-and-run test
asserts its postings file is byte-identical to the simulation's).
Where no `cobc` exists, a Python simulation of the same file
contract runs and is labelled as such in the API
(`engine`/`cobol_executed`/`engine_label`), the report, the UI and
the audit trail — COBOL execution is never faked.

Ops reconciliation (SCR-OPS-01 at `/ops`, ops sign-on): trial
balance with unbalanced-entry detection, INT-SUSPENSE vs queued
external transfers, INT-SETTLEMENT vs settled, queued ageing
buckets (0-1/2-3/4-7/8-30/31+ days), transfers by state, held
items, exceptions. API: `POST /api/v1/ops/eod-batch`,
`GET /api/v1/ops/eod-batch/latest`,
`GET /api/v1/reports/reconciliation`,
`GET /api/v1/reports/trial-balance` (ops role). Detail:
[docs/eod-batch.md](docs/eod-batch.md),
[ADR 0007](docs/adr/0007-cobol-eod-batch-and-ops.md). 58 tests total
(20 EOD/ops; the COBOL compile/run test runs where cobc is
installed, the MXscope validation test where the sibling repo is
present — both skip cleanly elsewhere).

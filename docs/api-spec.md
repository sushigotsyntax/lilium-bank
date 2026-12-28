# Lilium Bank — API Specification (sketch)

> Fictional bank, synthetic data only. This is a design sketch agreed before
> implementation; slice 1 implements the endpoints marked slice 1 and the
> OpenAPI document is generated/checked against the implementation then, in
> the same honesty pattern as BankApiScope's spec-vs-mock test.

## 1. Conventions

- Base path `/api/v1`. JSON request/response bodies, UTF-8.
- Money in JSON as an object, never a float:
  `{"amount_minor": 12500, "currency": "EUR"}`. A decimal string field
  (`"amount": "125.00"`) may be accepted on input and is converted exactly;
  responses always carry minor units so clients cannot round-trip through
  binary floating point.
- Every request may carry `X-Correlation-ID`; the server generates one if
  absent and always echoes it in the response header and in error bodies.
  Correlation IDs appear in logs and audit rows (LIL-NFR-02/03).
- Money-moving POSTs require `Idempotency-Key` (LIL-NFR-04, ADR 0004).
- Authentication: session cookie for the web UI; core API demo actors via
  `X-Demo-Actor` (labelled demo auth). Token auth arrived with the Open
  Banking module: OAuth2 client-credentials for TPPs (ADR 0006).
- Authorisation is role- and ownership-checked server-side on every route.
  A customer can never read another customer's account by guessing an ID:
  not-found and not-yours return the same 404 shape. Debtor ownership is
  enforced in the service layer (`BankService`), so the web transfer
  form, this API and any wrapper over the service share one check; ops
  is exempt (as on account reads), and the standing-order batch
  (`system`) and SCA-authorised PIS (`tpp`) act under their own mandates.
  Transfer reads follow the same rule (`BankService.get_transfer`): a
  customer reads only transfers where they hold the debtor or creditor
  account, ops/system read any, and an unrelated customer gets the
  identical `404 NOT_FOUND` shape as a missing transfer — 404, not 403,
  so transfer IDs cannot be probed for existence (the same choice as
  account, customer and standing-order reads). Batch execution is the
  opposite shape: `POST /api/v1/standing-orders/run-due` (and the web
  action) requires an ops or system actor, enforced in the service
  layer (`run_due_standing_orders`); a customer is `403 FORBIDDEN`
  because the route's existence is not a secret, only its use is
  restricted. Anonymous is 401 on both.
- Transfers are atomic: ownership, idempotency, balance check, journal
  postings, fee, transfer row and audit commit or roll back together
  (`BEGIN IMMEDIATE`), so concurrent transfers serialise and cannot
  overspend. Malformed input is a 400 in the error shape below;
  unexpected failures are a logged 500 with correlation ID, never an
  unhandled crash.

## 2. Error model

One error shape everywhere (BankApiScope taught this lesson; Lilium keeps it):

```json
{
  "error": {
    "code": "INSUFFICIENT_FUNDS",
    "message": "Available balance is below the transfer amount.",
    "reason_code": "AM04",
    "correlation_id": "01J…",
    "details": [{"field": "amount", "issue": "exceeds_available_balance"}]
  }
}
```

- `code`: stable machine code from the catalogue below.
- `message`: human explanation, safe to show a customer, no internals.
- `reason_code`: ISO-style external reason where one genuinely applies
  (documented subset, not full code-list coverage).
- HTTP status carries the class: 400 validation, 401 unauthenticated,
  403 role-forbidden, 404 not found / not yours, 409 idempotency or state
  conflict, 422 business-rule rejection, 429 rate limited, 500 with
  correlation ID and no stack trace.

Catalogue (initial): `VALIDATION_FAILED`, `UNAUTHENTICATED`, `FORBIDDEN`,
`NOT_FOUND`, `IDEMPOTENCY_CONFLICT`, `ACCOUNT_FROZEN`, `ACCOUNT_CLOSED`,
`INSUFFICIENT_FUNDS` (AM04), `LIMIT_EXCEEDED`, `INVALID_IBAN`,
`KYC_NOT_VERIFIED`, `TRANSFER_STATE_CONFLICT`, `RATE_LIMITED`,
`INTERNAL_ERROR`.

## 3. Endpoints by slice

### Slice 1 — customers, accounts, internal transfers

| Method & path | Purpose | Notes |
| --- | --- | --- |
| `GET /api/v1/health` | Version, adapter (oracle/sqlite-demo), dependency status | Public; honest adapter label |
| `POST /api/v1/customers` | Register customer | Ops role; starts KYC `pending` |
| `GET /api/v1/customers/{id}` | Customer detail incl. KYC state | Self or ops/auditor |
| `POST /api/v1/customers/{id}/kyc-decisions` | Record KYC decision | Ops; writes `kyc_check` + audit |
| `POST /api/v1/accounts` | Open account | Verified customers only (LIL-FR-03). A customer opens only for themselves with the default no-overdraft limit; opening for someone else or granting an arranged overdraft is ops-only, capped at `overdraft_limit_minor` 500000 (€5,000, BR-03). `currency` EUR (default) or GBP (sort code + GB IBAN); other currencies refused |
| `GET /api/v1/accounts` | List own accounts with derived + available balance | Explains difference when holds exist |
| `GET /api/v1/accounts/{id}` | Account detail, IBAN, BIC `LILMDEFFXXX` | |
| `POST /api/v1/transfers/internal` | Create internal transfer | Idempotency-Key required; 201 with posting refs |
| `GET /api/v1/transfers/{id}` | Transfer detail incl. state, reason, journal entry | Debtor/creditor account holder, or ops/system; unrelated customer gets the same 404 as missing (service layer) |
| `GET /api/v1/accounts/{id}/postings` | Posting history, paginated | Cursor pagination, stable ordering |

### Slice 2 — external transfers and statements

| Method & path | Purpose | Notes |
| --- | --- | --- |
| `POST /api/v1/transfers/external` | Initiate SEPA-style transfer | Lifecycle per LIL-FR-19; SLEV semantics |
| `GET /api/v1/transfers?state=queued` | Ops queue view | Ops/auditor |
| `POST /api/v1/transfers/{id}/simulate-settlement` | Demo/batch simulation hook | Clearly labelled simulation; ops role (enforced in the service layer); disabled outside demo/dev |
| `POST /api/v1/transfers/{id}/reverse` | Reverse a settled internal transfer | Ops role (service layer); correction is a new journal entry (BR-07) |
| `POST /api/v1/demo/reset` (+ UI `POST /demo/reset`) | Wipe and reseed synthetic demo data | Ops role in the standalone app; anonymous/customer refused |
| `GET /api/v1/accounts/{id}/statement?from=&to=` | Statement JSON (opening, lines, closing) | Balance equation asserted server-side |
| `GET /api/v1/accounts/{id}/statement.xml` | camt.053-flavoured XML | Validated by MXscope in CI |
| `GET /api/v1/transfers/{id}/message.xml` | pacs.008-shaped XML for a queued transfer | MXscope seam, LIL-FR-21 |

### Slice 3 — standing orders, ops and audit

| Method & path | Purpose | Notes |
| --- | --- | --- |
| `POST /api/v1/standing-orders` | Create standing order | Internal or external creditor, weekly/monthly, start/end |
| `GET /api/v1/standing-orders` / `GET …/{id}` | List / get + execution history | |
| `PATCH …/{id}` | Amend amount/creditor/frequency/end | Active orders only; 409 otherwise |
| `DELETE …/{id}` / `POST …/{id}/cancel` | Cancel | Cancellation is a state, not a delete |
| `POST /api/v1/standing-orders/run-due` | Batch execution for a business date | Ops/system role only (service layer; customer 403, anonymous 401 — same for the web action); demo clock; idempotent per period; AM04 retries next business day ×2 then period skipped |
| `GET /api/v1/audit?correlation_id=` | Audit search | Ops/auditor, read-only; not yet built |
| `GET /api/v1/reports/reconciliation?as_of=` | Reconciliation report (alias `/api/v1/ops/reconciliation`) | LIL-FR-13/27, ops role; SCR-OPS-01 |
| `GET /api/v1/reports/trial-balance?as_of=` | Trial-balance subset + internal accounts | LIL-FR-13, ops role |
| `POST /api/v1/ops/eod-batch` | Run/replay EOD batch `{business_date}` | LIL-FR-31, ops role; 201 new, 200 replay |
| `GET /api/v1/ops/eod-batch/latest` / `…/{business_date}` | Last / stored EOD run incl. report + files | Ops role |

### Open Banking module (built 28 Dec 2026, LIL-FR-30)

Berlin Group-inspired AIS/PIS under `/api/v1/open-banking/...`, aliased
at `/v1/...` + `/oauth2/token` so BankApiScope's client drives Lilium
unchanged: OAuth2 client-credentials token, consent
create/get/status/delete/authorisations, AIS accounts/balances/
transactions (`Consent-ID` header), PIS
`payments/sepa-credit-transfers` initiate/get/status/authorisations,
funds-confirmations. Errors on this surface are Berlin-style
`tppMessages` (plus a `correlationId` extension), amounts are decimal
strings (floats refused), and PIS posts through the core ledger on SCA
approval. Full contract, lifecycle and honest scope:
[open-banking.md](open-banking.md), ADR 0006.

### Slice 6 — GBP accounts + FX conversion (built 28 Dec 2026, LIL-FR-32/33)

| Method & path | Purpose | Notes |
| --- | --- | --- |
| `GET /api/v1/fx/quote?from_currency=&to_currency=&amount_minor=` | FX quote | Demo mid EURGBP 0.8500 (synthetic, labelled), 0.5% spread, no fee; returns mid/customer rate, mid value, converted amount, spread — minor-unit exact, half-up |
| `POST /api/v1/transfers/fx` | Convert between own EUR/GBP accounts | Idempotency-Key required; ownership/funds in service layer; response carries `converted_amount` + `fx` (rates, spread, fee 0); postings balance per currency |

Currency guards: internal transfers and standing orders are
same-currency only (`422 CURRENCY_MISMATCH`); external transfers and
external standing orders from a GBP account are
`422 CURRENCY_NOT_SUPPORTED` (EUR SEPA only; GBP sort-code payments
not yet built); Open Banking PIS/funds-confirmation refuse non-EUR
debtors with a Berlin-style format error, while AIS lists GBP
accounts with GBP balances. Health and reconciliation report
`trial_balance_by_currency_minor` / `by_currency_minor`. Detail:
ADR 0008.

### Later modules (sketch only)

Cards and loans endpoints are deliberately not sketched until their
requirements are promoted from LIL-FR-28/29.

## 4. Pagination, filtering, versioning

Cursor pagination (`?cursor=&limit=`, max limit enforced) for postings and
transfers; offset pagination is rejected because posting lists grow at the
head. Filters are explicit query parameters, unknown parameters are a 400,
not silently ignored. Breaking changes require `/api/v2`; additive fields
do not. Deprecations are documented here before they happen.

Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

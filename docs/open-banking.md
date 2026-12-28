# Lilium Bank — Open Banking Module (LIL-FR-30)

> Fictional bank, synthetic data only. Berlin Group NextGenPSD2-*inspired*,
> not conformant and not certified. No mTLS, no eIDAS QWAC/QSEAL, no
> request signing, no real SCA — see "Honest scope" below and
> [ADR 0006](adr/0006-open-banking-module.md).

The module is a channel over Lilium's core, not a second bank: AIS reads
balances and transactions derived from ledger postings, and an authorised
PIS payment posts through the same double-entry ledger (and €0.50 external
fee) as a core transfer. The demo PSU is Lily Luu (current €2,500.00,
savings €10,000.00 at seed).

## Endpoints

Primary prefix `/api/v1/open-banking`; every route also answers under
`/v1` (and the token endpoint at `/oauth2/token`) so BankApiScope's
client shapes work unchanged.

| Method & path (after prefix) | Scope | Purpose |
| --- | --- | --- |
| `POST /oauth2/token` | — | OAuth2 client-credentials; body or HTTP Basic client auth, JSON or form |
| `POST /consents` | `ais` | Create consent (`received`); `allAccounts` or explicit PSU IBANs |
| `GET /consents/{id}` | `ais` | Consent detail |
| `GET /consents/{id}/status` | `ais` | `{"consentStatus": ...}` |
| `DELETE /consents/{id}` | `ais` | Terminate → `terminatedByTpp` |
| `POST /consents/{id}/authorisations` | `ais` | SCA simulation hook `{"decision":"approve"\|"deny"}` |
| `GET /accounts` | `ais` + `Consent-ID` | Consented accounts (`resourceId`, IBAN, BIC `LILMDEFFXXX`) |
| `GET /accounts/{resourceId}` | `ais` + `Consent-ID` | One consented account |
| `GET /accounts/{resourceId}/balances` | `ais` + `Consent-ID` | `closingBooked` + `interimAvailable`, derived from postings |
| `GET /accounts/{resourceId}/transactions` | `ais` + `Consent-ID` | Booked postings, `page`/`pageSize`, `dateFrom`/`dateTo` |
| `POST /payments/sepa-credit-transfers` | `pis` | Initiate (`RCVD`); optional `Idempotency-Key`; fee disclosed as `feeAmount` |
| `GET /payments/sepa-credit-transfers/{id}` | `pis` | Payment detail incl. core `transferId`/`transferState` once posted |
| `GET /payments/sepa-credit-transfers/{id}/status` | `pis` | `{"transactionStatus": ...}` |
| `POST /payments/sepa-credit-transfers/{id}/authorisations` | `pis` | SCA hook; approve posts through the ledger |
| `POST /funds-confirmations` | `cbpii` | `{"fundsAvailable": bool}` (amount only, fee excluded) |

Seeded TPPs (synthetic secrets, same as BankApiScope's mock, published on
purpose; only hashes stored): `tpp-ais-demo`/`ais-demo-secret` (`ais`),
`tpp-pis-demo`/`pis-demo-secret` (`pis`,`cbpii`),
`tpp-full-demo`/`full-demo-secret` (`ais`,`pis`,`cbpii`). Requesting a
scope beyond registered roles is `403 SERVICE_BLOCKED`; using a token
without the endpoint's scope is likewise `403 SERVICE_BLOCKED`.

## Lifecycles

Consent: `received → valid` (SCA approve) or `rejected` (deny);
`received|valid → expired` once `validUntil` passes (checked on read, so
an approve attempt on a lapsed consent returns `expired`/`failed`);
`DELETE → terminatedByTpp`. AIS with a non-`valid`, foreign or missing
consent is `403 CONSENT_INVALID`; an account outside the consent reads
as `404 RESOURCE_UNKNOWN` (not-yours = not-found, api-spec §1).
`frequencyPerDay` (integer 1–100, default 4) is enforced: each AIS
accounts/account/balances/transactions request against a valid consent
counts once per UTC calendar day (counted in `ob_consent_access`,
check-and-increment in one transaction); the access that would exceed
the limit is refused `429 ACCESS_EXCEEDED` in `tppMessages` shape and
is not counted. A new consent, or the next calendar day, restores
access. Consent status/authorisation calls do not count.

Payment: `RCVD → ACTC` on SCA approve once posted to the ledger (external
creditor: core transfer `queued` for settlement, €0.50 fee posting;
Lilium creditor: internal transfer `settled`, no fee), or `RCVD → RJCT`
on deny, or on approve with insufficient funds including fee
(`reasonCode: AM04`, `tppMessages` warning, nothing posts). Authorising
a non-`RCVD` payment is `409 PAYMENT_NOT_AUTHORISABLE` — together with a
core idempotency key derived from the payment ID, a payment cannot post
twice. Initiation with a repeated `Idempotency-Key` + same body replays
the original `201`; same key + different body is
`409 IDEMPOTENCY_CONFLICT`.

Amounts on the wire are Berlin decimal strings (`"2500.00"`); floats are
refused. `amountMinor`/`feeMinor` integer fields are documented Lilium
extensions. Errors are Berlin-style
`{"tppMessages":[{"category":"ERROR","code":"...","text":"..."}]}`
plus a `correlationId` extension; `X-Correlation-ID` or `X-Request-ID`
is accepted and both are echoed. Every state change writes an audit row
(actor type `tpp`) and a structured JSON log line (metadata only).

## Requirements trace (LIL-FR-30)

| Requirement | Where | Test (`tests/test_open_banking.py`) |
| --- | --- | --- |
| TPP registry + OAuth2 scopes | `open_banking.py: issue_token/authenticate`, `tpp_client`/`oauth_token` | `test_token_issue_bad_secret_and_scope_escalation`, `test_scope_enforcement_ais_cannot_pay_pis_cannot_read` |
| Consent lifecycle incl. SCA hook | `create/authorise/delete_consent`, `ob_consent` | `test_consent_flow_and_ais_balances_from_ledger`, `test_sca_deny_rejects_consent_and_blocks_ais`, `test_consent_expiry_and_termination` |
| AIS from real ledger | `ais_accounts/balances/transactions` | `test_consent_flow_and_ais_balances_from_ledger` (core transfer moves AIS balance), `test_ais_transactions_derived_from_postings`, `test_consent_scoped_to_one_account` |
| PIS through ledger + fee | `initiate/authorise_payment` → core transfers | `test_pis_external_moves_balance_plus_fee`, `test_pis_internal_creditor_no_fee` |
| Deny / insufficient funds `RJCT` | `authorise_payment` | `test_pis_deny_and_insufficient_funds_rjct` |
| Idempotency replay/conflict | `initiate_payment`, state guard | `test_pis_idempotency_replay_conflict_and_double_authorise` |
| `tppMessages`, correlation IDs | `OBError`, `register_open_banking` | `test_correlation_id_echoed_in_error_body`, error assertions throughout |
| BankApiScope compatibility | `/v1` + `/oauth2/token` aliases | `test_bankapiscope_alias_paths_and_funds_confirmation`, `test_demo_reset_reseeds_tpp_registry` |
| `frequencyPerDay` enforcement | `_count_ais_access`, `ob_consent_access` | `test_frequency_per_day_enforced_and_new_consent_allowed`, `test_frequency_per_day_resets_next_calendar_day`, `test_frequency_per_day_must_be_sane_integer` (in `tests/test_review_fixes.py`) |

## BankApiScope compatibility — and deliberate differences

Verified 28 Dec 2026 by driving Lilium over HTTP with BankApiScope's own
`BankApiClient(base_url=...)`: authenticate → consent → SCA approve →
accounts/balances/transactions → PIS initiate/authorise/status → funds
confirmation → consent delete → AIS refused. (Its in-process WSGI
transport passes a 2-argument `start_response`; Bottle calls it with the
WSGI-standard optional `exc_info`, so use the HTTP transport against
Lilium.) Differences from the mock ASPSP, all deliberate:

- Balances/transactions are Lily's real Lilium ledger (seed €2,500 /
  €10,000), `resourceId` is the core account ID, IBANs are Lilium-issued.
- External PIS debits amount **+ €0.50 fee** (disclosed as `feeAmount`
  at initiation); a creditor IBAN held at Lilium settles internally,
  fee-free. The mock debits the amount only.
- Consent `access.accounts` IBANs must be held by the PSU at Lilium
  (`400 FORMAT_ERROR` otherwise); the mock accepts any valid IBAN.
- Extra extension fields (`amountMinor`, `feeAmount`, `transferId`,
  `transferState`, `reasonCode`, `correlationId`) ride alongside the
  Berlin shapes; nothing Berlin-shaped was renamed or removed.
- Demo reset is Lilium's `POST /api/v1/demo/reset` (ops demo actor
  required in the standalone app), which also reseeds the TPP registry;
  there is no unauthenticated `/test/reset`.

## Honest scope

Inspired by Berlin Group NextGenPSD2; **not conformant, not certified,
not a licensed ASPSP**. Not implemented: mTLS, eIDAS QWAC/QSEAL
validation, request signing, FAPI, real SCA (redirect/decoupled/device),
PSU authentication beyond the seeded demo PSU, UK OBIE variant,
non-EUR payments. The SCA
authorisations endpoint is a labelled simulation hook, as in
BankApiScope.

Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo
and artwork are all rights reserved.

# ADR 0006 — Open Banking module: Berlin-inspired channel over the real ledger

Status: accepted (28 Dec 2026). Code MIT © 2026 Manvi Singh (see LICENSE);
the Lilium Bank name, logo and artwork are all rights reserved.

## Context

LIL-FR-30 and ADR 0005 reserved Open Banking as a channel over the core,
never a second core, Berlin Group-inspired first and tested by
BankApiScope's framework. BankApiScope's mock ASPSP already defines the
shapes (consent/SCA/AIS/PIS, `tppMessages`, seeded demo TPPs) against
in-memory mock balances. The point of building the module in Lilium is
the opposite: the same shapes over real ledger postings, so an AIS
balance and a PIS debit are the core bank's own numbers.

Two decisions needed settling: where the routes live (Lilium's
`/api/v1` convention vs BankApiScope's `/v1` + `/oauth2/token`), and how
much of PSD2 reality to simulate honestly.

## Decision

- **Routes:** primary surface `/api/v1/open-banking/...` (api-spec §1
  convention), plus `/v1/...` and `/oauth2/token` aliases with identical
  handlers. BankApiScope's client drives Lilium over HTTP by changing
  only the base URL; Lilium's own docs teach the prefixed paths.
- **TPP identity:** OAuth2 client-credentials against a seeded registry
  (`tpp_client`), scopes `ais`/`pis`/`cbpii` bounded by registered
  roles. Secrets are synthetic, identical to BankApiScope's mock, stored
  only as SHA-256 hashes; tokens likewise hashed, 1-hour TTL.
- **Consent:** `received → valid` (SCA approve) / `rejected` (deny),
  `expired` when `validUntil` passes (evaluated on read, no batch job),
  `terminatedByTpp` on DELETE. Consent binds to the demo PSU (Lily Luu)
  and to either `allAccounts` or an explicit IBAN list validated against
  accounts the PSU actually holds. AIS requires `Consent-ID` + a `valid`
  consent owned by the calling TPP; not-yours reads as not-found.
- **SCA:** deterministic approve/deny simulation hook
  (`POST .../authorisations {"decision": ...}`), labelled simulation
  everywhere, exactly as BankApiScope does. No PSU redirect, no device.
- **AIS:** accounts/balances/transactions derived from postings
  (ADR 0002). Balances are Berlin decimal strings; `amountMinor` is a
  documented Lilium extension so clients need not parse decimals.
- **PIS:** initiation creates an `RCVD` payment and discloses the fee up
  front (`feeAmount`, extension). SCA approval posts through the core
  service: Lilium creditor → internal transfer, no fee; external
  creditor → SEPA-style external transfer, €0.50 fee posting, `queued`
  core state, payment status `ACTC`. Insufficient funds including fee →
  `RJCT`/`AM04` with a `tppMessages` warning and no posting. Deny →
  `RJCT`, nothing posts.
- **Idempotency:** `Idempotency-Key` optional on initiation (Berlin/
  BankApiScope behaviour), replay/conflict when present. This differs
  from the core API's mandatory key (ADR 0004) deliberately: the
  money-moving step here is SCA authorisation, which is state-guarded
  (`RCVD` only, else 409) and posts under a core idempotency key derived
  from the payment ID, so a payment cannot post twice by either route.
- **Errors/observability:** Berlin-style `tppMessages` on both prefixes,
  plus a `correlationId` extension field; `X-Correlation-ID` or
  `X-Request-ID` accepted and both echoed. Structured JSON logs
  (metadata only) and audit rows with actor type `tpp`.
- **Licence (same change):** code MIT © 2026 Manvi Singh; Lilium Bank
  name/logo/artwork all rights reserved — the QAlytics/MXscope/
  BankApiScope split. Resolves requirements §8.6 / roadmap slice-2 exit
  item; repository visibility itself is the owner's separate action.

## Honest scope (not implemented, by design)

No mTLS, no eIDAS QWAC/QSEAL certificate validation, no request
signing, no FAPI profile, no real SCA/redirect/decoupled flow, no
consent frequency-per-day enforcement (stored, not enforced — same as
the mock), no UK OBIE variant in Lilium (BankApiScope keeps that shape),
EUR only. "Berlin Group-inspired", never "conformant" or "certified".

## Consequences

- AIS/PIS can never drift from the ledger: there is one balance, derived
  one way. A core transfer is visible via AIS immediately (tested).
- BankApiScope gains a second, real-ledger target; differences from its
  mock (fee, internal-creditor path, consent IBAN validation, resource
  IDs, balances) are enumerated in docs/open-banking.md so tests can
  assert them rather than trip over them.
- The demo reset reseeds the TPP registry and wipes consents/payments/
  tokens with everything else; registry seeding is idempotent so a
  pre-module database gains TPPs on boot.
- Oracle target gains `db/oracle/004_open_banking.sql` mirroring the
  four new tables (documentation sketch, ADR 0003 pattern).

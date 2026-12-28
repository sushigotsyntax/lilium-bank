# Lilium Bank — Data Model

> Fictional bank, synthetic data only. Oracle is the target database; the
> SQLite demo adapter implements the same logical model (ADR 0003). The DDL
> sketch lives in [../db/oracle/001_schema.sql](../db/oracle/001_schema.sql)
> and is documentation until slice 1 applies it.

## 1. Principles

1. **Money is integer minor units** (`amount_minor NUMBER(19)`) plus an
   explicit `currency CHAR(3)`. No floats, no bare decimals without scale
   discipline. EUR exponent 2 is data, not an assumption baked into column
   types.
2. **Postings are truth.** Balances are derived (ADR 0002). No mutable
   balance column is a source of truth.
3. **Immutability where it matters.** Postings and audit rows are
   insert-only for the application user. Corrections are reversing entries.
4. **Constraints in the database**, not only in Python: foreign keys, check
   constraints, uniqueness. A buggy service must not be able to create
   money or orphan a posting.
5. **Every row knows its provenance**: created-at timestamp, actor where
   meaningful, correlation ID on money-moving and audit rows.

## 2. Entity-relationship diagram

```mermaid
erDiagram
    CUSTOMER ||--o{ ACCOUNT_HOLDER : holds
    ACCOUNT ||--o{ ACCOUNT_HOLDER : "held by"
    CUSTOMER ||--o{ KYC_CHECK : "checked by"
    ACCOUNT ||--o{ POSTING : "posted to"
    JOURNAL_ENTRY ||--|{ POSTING : contains
    TRANSFER ||--o| JOURNAL_ENTRY : "settles via"
    TRANSFER ||--o| TRANSFER : "reverses / reversed by"
    ACCOUNT ||--o{ TRANSFER : "debtor"
    STANDING_ORDER ||--o{ TRANSFER : generates
    IDEMPOTENCY_KEY ||--o| TRANSFER : "created"
    AUDIT_LOG }o--|| CUSTOMER : "actor (nullable for system)"
```

Internal (non-customer) accounts — SEPA clearing suspense, fee income,
settlement — are rows in `account` with `account_type = 'internal'` and no
holders, so the ledger balances inside one table. This is deliberate: a
separate internal-accounts table would invite unbalanced thinking.

## 3. Tables

### customer
`customer_id` PK, `customer_number` unique, `legal_name`, `date_of_birth`,
address fields (`address_line`, `town`, `postcode`, `country_code`),
`email`, `status` (`active|suspended|closed`), `kyc_status`
(`pending|verified|rejected`), `created_at`, `updated_at`.
Seeded example: Lily Luu (they/them; pronouns are presentation data, stored
only if the UI needs them, never used for decisions).

### kyc_check
`kyc_check_id` PK, `customer_id` FK, `check_type`, `result`,
`evidence_reference` (synthetic string), `decided_by`, `decided_at`.
History, not just current state: `customer.kyc_status` is the latest
decision, this table proves how it got there.

### account
`account_id` PK, `account_number` unique, `iban` unique (nullable for
internal accounts), `bic` default `LILMDEFFXXX`, `account_type`
(`current|savings|internal`), `currency` (`EUR|GBP`, slice 6),
`sort_code` (GBP accounts only), `status`
(`open|frozen|closed`), `overdraft_limit_minor` default 0,
`opened_at`, `closed_at`. No balance column (see §1.2).

### account_holder
`account_id` FK, `customer_id` FK, `role` (`primary|joint|viewer`),
PK (`account_id`, `customer_id`). Present from slice 1 even if the UI only
creates primary holders, so joint accounts (LIL-FR-08) are data, not a
migration.

### journal_entry
`entry_id` PK, `entry_type` (`transfer|fee|reversal|opening|adjustment`),
`value_date`, `booking_timestamp`, `correlation_id`, `reverses_entry_id`
FK nullable, `narrative`. An entry is the atomic unit: its postings sum to
zero or the entry does not exist.

### posting
`posting_id` PK, `entry_id` FK, `account_id` FK,
`amount_minor` signed (credit positive, debit negative — one convention,
documented everywhere, tested), `currency`, `sequence_no` within entry.
Unique (`entry_id`, `sequence_no`). Insert-only.

### transfer
`transfer_id` PK, `transfer_type`
(`internal|external_sepa|fx_conversion`),
`debtor_account_id` FK, `creditor_account_id` FK nullable (internal),
`creditor_iban`, `creditor_name` (external), `amount_minor`, `currency`,
`remittance_information`, `end_to_end_reference`, `state`
(`received|validated|held|queued|sent|settled|rejected|returned`),
`reason_code` nullable, `requested_execution_date`, `value_date`,
`journal_entry_id` FK nullable, `reverses_transfer_id` FK nullable,
`standing_order_id` FK nullable, `correlation_id`, timestamps.
State transitions are enforced in the service layer and checked by a
constraint on allowed state values; transition history goes to audit.

### standing_order (slice 3)
`standing_order_id` PK, `debtor_account_id` FK, creditor fields as in
transfer, `amount_minor`, `currency`, `frequency`, `start_date`,
`end_date`, `next_execution_date`, `status`, `failure_count`,
`last_failure_reason`.

### idempotency_key
`idempotency_key` PK (client-supplied, scoped per actor), `actor_id`,
`request_hash`, `transfer_id` FK, `created_at`, `expires_at`.
Same key + same hash → replay original; same key + different hash → 409
(ADR 0004).

### audit_log
`audit_id` PK, `occurred_at`, `actor_type` (`customer|ops|auditor|system|tpp`),
`actor_id` nullable, `action`, `entity_type`, `entity_id`,
`before_state`, `after_state`, `correlation_id`, `detail` (JSON text,
minimised). Insert-only; no update/delete grants for the app user.

### Open Banking tables (built 28 Dec 2026, LIL-FR-30)
`tpp_client` (seeded registry, secret hashes only), `oauth_token`
(hashed, scoped, expiring), `ob_consent` (PSU-bound, IBAN access list,
`received/valid/rejected/expired/terminatedByTpp`),
`ob_consent_access` (per-consent, per-UTC-day AIS access counter
enforcing `frequencyPerDay`), `ob_payment`
(`RCVD/ACTC/RJCT`, fee, core `transfer_id` once posted, per-TPP
idempotency key). Oracle sketch: `db/oracle/004_open_banking.sql`;
detail in docs/open-banking.md / ADR 0006.

### EOD batch tables (built 28 Dec 2026, LIL-FR-31)
`batch_run` (one row per business date — the idempotency key;
engine, totals, and the extract/postings/report files as text) and
`batch_run_item` (per-account interest/fee/fee-skipped rows linked to
their journal entries; UNIQUE per run+account+kind).
INT-INTEREST-EXPENSE joined the internal chart of accounts. Oracle
sketch: `db/oracle/005_eod_batch_ops.sql`; detail in
docs/eod-batch.md / ADR 0007.

### Later-module tables (recorded, not yet designed in detail)
`card`, `card_hold` (cards), `loan`, `repayment_schedule` (loans).
Named here so slice-1 naming does not collide with them later.

## 4. Key constraints and invariants

- Σ postings per journal entry **per currency** = 0, enforced by the PL/SQL posting
  procedure and a deferred validation (Oracle: compound trigger or
  procedure-only write path with revoked direct inserts — slice-1 decision,
  recorded in ADR 0002 follow-up). SQLite adapter: equivalent trigger.
- Posting currency = account currency. Since slice 6 (ADR 0008) an
  entry may span currencies (FX conversion) but must balance to zero
  **within each currency**; FX rows additionally carry
  `fx_mid_rate`, `fx_customer_rate`, `fx_spread_bps`,
  `converted_amount_minor`, `converted_currency`, `spread_minor`
  (rates as decimal strings, never floats).
- `amount_minor <> 0` on postings; transfer amounts `> 0`.
- IBAN uniqueness; account number uniqueness; customer number uniqueness.
- Closed accounts accept no postings (service check + trigger guard).
- Transfer state in the allowed set; `reason_code` required when state is
  `rejected` or `returned`.
- Foreign keys everywhere; no orphan postings, holders, or audit entities.

## 5. PL/SQL package outline (target)

Package `lilium_ledger`:

- `post_entry(p_entry_type, p_value_date, p_correlation_id, p_postings)`
  — validates balance-to-zero, account states and currencies, inserts entry
  + postings atomically, returns `entry_id`. The only write path to
  `posting` for the application user.
- `reverse_entry(p_entry_id, p_reason, p_correlation_id)` — creates the
  mirror entry referencing the original; refuses to reverse a reversal
  without an explicit override flag.
- `derived_balance(p_account_id, p_as_of)` — Σ postings; the balance
  function every report uses.
- `available_balance(p_account_id)` — derived minus active holds/held
  transfers (BR-02).
- `trial_balance(p_as_of)` — per-account balances plus proof totals for
  reconciliation (LIL-FR-13).

Business rules that need product judgement (limits, cut-offs, hold
thresholds) stay in the Python service layer where they are unit-testable;
PL/SQL enforces integrity invariants. That split is deliberate and is the
answer to assumption A2 in requirements §6.

## 6. Seed data (synthetic)

- Lily Luu, verified customer; EUR current + savings accounts with
  checksum-valid fictional IBANs under BIC `LILMDEFFXXX`.
- Internal accounts: SEPA clearing suspense, fee income, settlement.
- Opening balances created as opening journal entries against settlement —
  even seed money obeys double entry, so the trial balance balances from
  the first row.
- A second synthetic customer for internal-transfer demos, clearly fictional.

Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

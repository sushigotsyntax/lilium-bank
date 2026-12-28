# Lilium Bank — Requirements

> Fictional bank, synthetic data only. See the disclaimer in the
> [README](../README.md). Requirement IDs are stable: tests, defects and
> QAlytics traceability rows reference them, so an ID is never reused for a
> different meaning. Retired requirements are marked retired, not deleted.

## 1. Vision

Lilium Bank models the core of a small retail bank well enough to reason
about it like a systems analyst: how a customer is onboarded, how an account
gets an IBAN, how money actually moves (balanced ledger postings, not a
balance column someone updates), how an external SEPA-style payment leaves
the building, and how a statement proves what happened.

The point is not feature count. The point is a small system where every
number can be explained: any balance can be re-derived from postings, any
transfer can be traced from API request to ledger entry to statement line,
and any rule in this document can be pointed at in code and in tests.

Success looks like:

1. A reviewer can follow one transfer end to end — request, validation,
   postings, audit trail, statement — without asking the author.
2. The sibling tools connect honestly: MXscope validates Lilium-shaped
   messages, BankApiScope's fictional bank and Lilium are the same bank,
   QAlytics gates Lilium releases from its own test evidence.
3. Every simplification is written down as a simplification, with the real
   banking behaviour it stands in for.

## 2. Actors

| Actor | Who they are | What they do in Lilium |
| --- | --- | --- |
| **Customer** | Example persona **Lily Luu** (they/them), a retail customer with a current account and a savings account | Views accounts and statements, makes internal and external transfers, sets up standing orders (later slice) |
| **Operations user** | Back-office staff member | Opens/closes accounts, reviews held or rejected transfers, runs end-of-day batch, investigates audit trails |
| **Auditor** | Read-only reviewer (internal audit / external reviewer stand-in) | Reads ledger, audit log and reports; cannot mutate anything |
| **Third-party provider (TPP)** | A BankApiScope-style AIS/PIS client | Later module: accesses accounts and initiates payments under customer consent and SCA, PSD2-style |
| **System / batch** | Scheduled jobs, including the EOD batch module | Standing-order execution, statement generation, housekeeping, reconciliation checks |

Authentication in early slices is deliberately thin (seeded demo users,
session cookie, role check). Real identity proofing, SCA devices and
credential management are out of scope (§7); the requirements below state
where the seams are so the thin version does not paint the design into a
corner.

## 3. Functional requirements

Priority key: **M** = must for the slice that introduces it, **S** = should,
**C** = could / later module. "Slice" refers to [roadmap.md](roadmap.md).

### 3.1 Customers and onboarding (KYC-lite)

- **LIL-FR-01 (M, slice 1)** The system shall register a customer with legal
  name, date of birth, residential address (structured: town and country at
  minimum), email, and a customer number that is unique and never reused.
- **LIL-FR-02 (M, slice 1)** Registration shall record KYC-lite checks as
  explicit states (`pending`, `verified`, `rejected`) with who/what decided
  and when. "KYC-lite" means document references are recorded as synthetic
  strings; no real identity documents are stored or checked.
- **LIL-FR-03 (M, slice 1)** A customer whose KYC state is not `verified`
  shall not be able to open an account or send a transfer. The rejection
  shall name the reason, not fail silently.
- **LIL-FR-04 (S, slice 2)** Operations shall be able to suspend and
  reactivate a customer; suspension blocks outbound transfers but not
  inbound credits or statement access.

### 3.2 Accounts

- **LIL-FR-05 (M, slice 1)** The system shall open current and savings
  accounts for a verified customer, each with a unique account number and an
  IBAN generated with correct ISO 13616 check digits. The bank's fictional
  BIC is `LILMDEFFXXX`.
- **LIL-FR-06 (M, slice 1)** Account lifecycle states shall be `open`,
  `frozen`, `closed`. Closed accounts reject all postings; frozen accounts
  reject outbound transfers but accept inbound credits. Closure requires a
  zero derived balance.
- **LIL-FR-07 (M, slice 1)** Each account shall have a single currency.
  Slice 1–2 support EUR only; multi-currency is a later decision, not an
  accident of the schema (see §8, assumption A3).
- **LIL-FR-08 (S, slice 2)** The system shall support joint holders as an
  account-to-customer relationship with a role (`primary`, `joint`,
  `viewer`), rather than assuming one owner per account in the schema.

### 3.3 Double-entry ledger

- **LIL-FR-09 (M, slice 1)** Every movement of money shall be recorded as a
  journal entry containing two or more postings whose signed amounts sum to
  exactly zero. Unbalanced entries shall be rejected at the database layer,
  not only in application code.
- **LIL-FR-10 (M, slice 1)** Account balance shall always be derived from
  postings. No table shall store a mutable balance as the source of truth.
  (A cached balance for display is permitted only if it is rebuildable and
  reconciled; see architecture §5.)
- **LIL-FR-11 (M, slice 1)** Postings shall be immutable. Corrections shall
  be made by reversing entries that reference the original entry, never by
  updating or deleting a posting.
- **LIL-FR-12 (M, slice 1)** The chart of accounts shall include internal
  accounts (e.g. SEPA clearing suspense, fee income, cash/settlement) so
  external payments balance inside the ledger before they settle outside it.
- **LIL-FR-13 (built 28 Dec 2026, v0.5.0)** The system shall provide a
  trial-balance / reconciliation report proving total debits equal total
  credits and that derived balances match any cached balances. (No cached
  balance exists — BR-01 — so the report states that and instead proves
  the ledger against itself: no unbalanced journal entries, suspense =
  queued external total, settlement = settled external total. SCR-OPS-01,
  docs/eod-batch.md.)

### 3.4 Internal transfers

- **LIL-FR-14 (M, slice 1)** A customer shall be able to transfer between two
  Lilium accounts (own or another customer's) with amount, currency,
  remittance information, and optional end-to-end reference.
- **LIL-FR-15 (M, slice 1)** Internal transfers shall settle immediately and
  atomically: either both postings exist or neither does. Partial states
  shall be impossible, not merely unlikely.
- **LIL-FR-16 (M, slice 1)** Transfer creation shall be idempotent under a
  client-supplied idempotency key (see LIL-NFR-04): a replay returns the
  original transfer; the same key with a different body is a conflict.
- **LIL-FR-17 (S, slice 2)** Transfers above a configurable threshold shall
  require operations release (`held` state) before posting. The threshold is
  configuration, not a magic number in code.

### 3.5 SEPA-style external transfers

"SEPA-style" is honest wording: Lilium imitates the shape and lifecycle of a
SEPA credit transfer. It does not connect to any clearing system and claims
no scheme conformance.

- **LIL-FR-18 (M, slice 2)** A customer shall be able to initiate an external
  credit transfer to a creditor IBAN, with creditor name, amount, remittance
  information, requested execution date, and charge bearer `SLEV` semantics
  (charges shared per scheme rules, as in MXscope's SEPA profile).
- **LIL-FR-19 (M, slice 2)** External transfers shall follow an explicit
  lifecycle: `received → validated → queued → sent → settled`, with
  `rejected` and `returned` as terminal outcomes carrying a reason code
  (ISO-style external codes such as `AC04`, `AM04`, `RR01` used as
  documented examples, not a claim of full code-list coverage).
- **LIL-FR-20 (M, slice 2)** On sending, the debtor account shall be debited
  against the SEPA clearing suspense account; on simulated settlement the
  suspense account is cleared. A return shall post reversing entries and
  reference the original transfer.
- **LIL-FR-21 (S, slice 2)** The system shall be able to render a queued
  external transfer as a pain.001-shaped / pacs.008-shaped XML document that
  MXscope can validate, and to ingest a pacs.002-shaped status report to
  drive the lifecycle. This is the MXscope integration seam.
- **LIL-FR-22 (S, slice 3)** Cut-off times shall be modelled: transfers
  received after the cut-off are queued for the next business day, using a
  configurable business-day calendar (weekends plus a synthetic holiday
  list).

### 3.6 Standing orders and scheduled payments

- **LIL-FR-23 (S, slice 3)** A customer shall be able to create a standing
  order (fixed amount, creditor, frequency, start/end dates). Execution is
  by batch; a failed execution (insufficient funds) shall be recorded with a
  reason and shall not silently retry forever — retry policy is explicit
  configuration.
- **LIL-FR-24 (C, later)** Direct-debit mandates (pain.008-shaped) are a
  candidate module, reusing MXscope's pain.008 rules as the validation
  reference. Not committed; listed so the ledger design does not preclude it.

### 3.7 Statements and reporting

- **LIL-FR-25 (M, slice 2)** The system shall produce account statements for
  a period showing opening balance, each posting with running balance, and
  closing balance, satisfying: closing = opening + credits − debits.
- **LIL-FR-26 (S, slice 2)** Statements shall also be exportable as a
  camt.053-flavoured XML document that MXscope validates (including its
  signed balance-equation rule). "Flavoured" is deliberate: a documented
  subset, not full camt.053 conformance.
- **LIL-FR-27 (built 28 Dec 2026, v0.5.0, audit search excepted)**
  Operations and auditor roles shall have read-only reports: transfers by
  state, held items, audit-trail search by correlation ID, customer or
  account. (Built: reconciliation report with transfers by state, held
  items — honestly empty until LIL-FR-17 — queued ageing and exceptions,
  ops-role API + SCR-OPS-01. Audit-trail search API remains unbuilt.)

### 3.8 Later modules (requirements recorded, not yet scheduled in detail)

- **LIL-FR-28 (C, later)** *Cards*: card issuance against an account,
  authorisation holds as ledger postings against a card-holds internal
  account, clearing and presentment. Recorded because holds affect the
  available-balance rule (§5) and must not be retrofitted painfully.
- **LIL-FR-29 (C, later)** *Loans*: loan account, disbursement posting,
  repayment schedule, interest accrual entries. Interest calculation method
  is an open decision (§8).
- **LIL-FR-30 (built 28 Dec 2026, v0.4.0)** *Open Banking module*:
  PSD2-style consent, SCA simulation, AIS (accounts/balances/transactions)
  and PIS (payment initiation) endpoints over Lilium's real (synthetic)
  ledger data, tested by BankApiScope's client over HTTP. Berlin
  Group-inspired, not conformant; UK variant remains BankApiScope's shape.
  Detail: docs/open-banking.md, ADR 0006.
- **LIL-FR-31 (built 28 Dec 2026, v0.5.0; superseded same day)**
  *EOD batch module*: originally scoped as a COBOL batch program;
  superseded 28 Dec 2026 by Manvi's decision to remove COBOL — the
  end-of-day batch is Python-native, reading and writing fixed-width
  files exchanged with the core. The file contract is part of the
  requirement, not an afterthought. (Savings interest 2.50% p.a.
  ACT/365 daily, €2.50 month-end current-account fee with
  AM04/FROZEN skips, trial-balance report; fixed-width
  extract/postings contract; idempotent per business date —
  ADR 0007, docs/eod-batch.md.)

### 3.9 Multi-currency: GBP accounts and FX (slice 6)

- **LIL-FR-32 (built 28 Dec 2026, v0.6.0)** Accounts shall carry an
  explicit currency, EUR or GBP. A GBP account has a sort code,
  8-digit account number and GB IBAN; opening supports both
  currencies under the existing role/ownership rules and refuses
  unsupported currencies. Lily Luu is seeded with a GBP current
  account (£1,200) beside her EUR current/savings.
- **LIL-FR-33 (built 28 Dec 2026, v0.6.0)** A customer shall be able
  to convert between own EUR and GBP accounts at a visible rate:
  deterministic demo mid EURGBP 0.8500 (synthetic, labelled not
  market data), 0.5% spread on the customer rate, no separate fee.
  Quote before execution shows mid rate, customer rate, spread and
  converted amount. Postings balance per currency (FX position +
  spread-income internal accounts); rounding is half-up to minor
  units with the residual in spread income. Internal transfers and
  standing orders are same-currency only; external payments and
  Open Banking PIS remain EUR-only and refuse GBP clearly. Trial
  balance is reported per currency. Detail: ADR 0008.

## 4. Non-functional requirements

- **LIL-NFR-01 Security.** Passwords (where demo users exist) hashed with a
  modern KDF; sessions HttpOnly, SameSite, expiring; authorisation checked
  server-side per role on every route; all SQL parameterised; output
  escaped by the template engine; security headers set. No secrets in the
  repository. Synthetic data only — a real-data leak must be impossible by
  construction, not by policy alone.
- **LIL-NFR-02 Auditability.** Every state-changing operation writes an
  append-only audit record: actor, action, entity, before/after state where
  meaningful, timestamp, correlation ID. Audit records are never updated or
  deleted by application code.
- **LIL-NFR-03 Observability.** Structured JSON logs with correlation IDs
  propagated from HTTP request through service layer to database calls.
  Logs contain metadata, never credentials, full IBANs of real people
  (there are none, but the habit is the point), or request bodies containing
  secrets. A health endpoint reports version and dependency status.
- **LIL-NFR-04 Idempotency.** All money-moving POST endpoints require an
  idempotency key; semantics per LIL-FR-16. Keys are stored with a hash of
  the request body and the resulting resource ID, with a documented expiry.
- **LIL-NFR-05 Integrity.** Database constraints (foreign keys, checks,
  uniqueness) enforce invariants independently of application code, so a bug
  in one layer cannot create money. Amounts are integer minor units;
  currency is explicit on every amount-bearing row.
- **LIL-NFR-06 Performance (honest scale).** This is a portfolio system, not
  a benchmark. Targets are sanity bounds, not invented metrics: interactive
  pages usable on a free-tier demo host; statement generation for a seeded
  account effectively instant; no N+1 query patterns in list views. Any
  future performance claim must come from a measurement recorded in the repo.
- **LIL-NFR-07 Availability / demo honesty.** The public demo may sleep on a
  free tier; the UI shall say so rather than pretending otherwise. Demo data
  resets on a documented schedule and the UI states that data is synthetic
  and ephemeral.
- **LIL-NFR-08 Accessibility and usability.** Semantic HTML, labelled forms,
  keyboard-operable flows, sufficient contrast, works at phone width.
  Design system consistent with the portfolio / Sushi Labs (cream, ink
  navy, lavender accents; technical first, cute as signature).
- **LIL-NFR-09 Portability of the core.** Business rules live in a service
  layer independent of Bottle and of the database adapter, so the Oracle
  target and the SQLite demo adapter run the same rules. Adapter-specific
  behaviour is a defect, not a feature.
- **LIL-NFR-10 Documentation as a deliverable.** Requirements, ADRs and API
  docs are updated in the same change as the behaviour they describe.
  Traceability from `LIL-FR-*` to tests is maintained for QAlytics.

## 5. Business rules

- **BR-01 Derived balance.** Balance(account, t) = Σ postings for the
  account up to t. There is no other balance.
- **BR-02 Available balance.** Available = derived balance − active holds
  (card authorisations later; held transfers now). Outbound transfers check
  available balance, statements show derived balance, and the UI explains
  the difference when they differ.
- **BR-03 Overdraft policy.** Default: no overdraft. An outbound transfer
  that would take available balance below zero is rejected with reason
  `AM04`-style insufficient funds, unless the account has an explicit,
  configured overdraft limit. Overdraft is a product decision (§8), not a
  silent default. Granting an arranged limit is an ops decision at
  account opening, capped at €5,000 (`overdraft_limit_minor` ≤ 500000;
  cap set 28 Dec 2026 when the previously uncapped field was reviewed);
  a customer opening their own account always gets the no-overdraft
  default, and opening an account for someone else is ops-only.
- **BR-04 Limits.** Per-transfer and per-day outbound limits are
  configuration per account type. Exceeding a limit rejects with a named
  reason; it never partially executes.
- **BR-05 Amount rules.** Amounts must be positive, in minor units, with at
  most the currency's decimal places (EUR: 2). Zero and negative transfer
  amounts are validation errors, not postings.
- **BR-06 Cut-offs and value dating.** External transfers have a requested
  execution date and a value date; after cut-off, execution rolls to the
  next business day (LIL-FR-22). Internal transfers value-date immediately.
- **BR-07 Reversals, not edits.** Any correction is a new journal entry
  referencing the original (LIL-FR-11). The original remains visible on
  statements with its reversal.
- **BR-08 Fees.** If a fee is charged, it is its own posting to fee income
  in the same journal entry or a linked entry — never netted invisibly into
  the transfer amount. (Whether Lilium charges fees at all is open, §8.)
- **BR-09 Reason codes.** Rejections and returns always carry a machine
  reason code plus a human explanation. "Failed" alone is not an acceptable
  outcome anywhere in the system.
- **BR-10 Synthetic-data rule.** Seeded people, IBANs and documents are
  fictional. IBANs are checksum-valid but belong to no one; the bank BIC is
  fictional. This rule outranks realism.

## 6. Assumptions challenged

Writing these down because each one, left implicit, would quietly shape the
build:

- **A1. "A balance column is simpler."** True and wrong for a bank model:
  it destroys auditability and makes reconciliation meaningless. Rejected in
  ADR 0002; derivation cost is trivial at this scale and cacheable honestly.
- **A2. "Oracle is overkill; just use Postgres/SQLite."** For production
  realism, Oracle + PL/SQL is the decided learning target (enterprise core
  banking still runs on it). The cost — heavier dev setup, no free hosted
  Oracle for the demo — is accepted and contained by ADR 0003's adapter.
  The assumption to challenge later is the reverse: if PL/SQL ends up
  holding business rules the Python layer cannot test, that is a design
  smell to revisit.
- **A3. "EUR-only is fine."** For slices 1–2, yes, and it matches the SEPA
  story. But currency must be explicit in the schema from day one, or
  adding GBP (UK Open Banking flavour in BankApiScope) becomes a migration
  instead of data. Schema is multi-currency-shaped; product is EUR-only
  until decided otherwise.
- **A4. "Auth can be bolted on later."** Only if actor and role are in the
  audit model and service signatures from the start. Thin auth now,
  real seams now.
- **A5. "The demo is the product."** No: the demo is a window. If demo
  constraints (SQLite, sleeping host, reset data) start dictating core
  design, the portfolio point is lost. ADR 0003 draws that line.
- **A6. "SEPA-style is close enough to claim SEPA."** It is not, and Lilium
  will not claim scheme conformance anywhere. MXscope validates against
  documented rulebooks; Lilium generates documents for MXscope to judge.
- **A7. "Batch is a gimmick."** It would be, as decoration. As a
  Python-native batch module with a real file contract, error handling
  and reconciliation, it demonstrates batch-integration understanding
  that the target roles actually ask about. (COBOL was removed from
  the stack on 28 Dec 2026; the batch discipline stayed.)

## 7. Out of scope (explicit)

- Real money, real customers, real payment scheme connectivity, real
  clearing/settlement, safeguarding, regulatory reporting.
- Real KYC/AML: document verification, sanctions screening, transaction
  monitoring. KYC-lite states are modelled; the checks behind them are not.
- Real SCA devices, eIDAS certificates (QWAC/QSEAL), mTLS, FAPI conformance.
  The Open Banking module simulates the flows, as BankApiScope does.
- Interest-bearing products beyond savings EOD accrual (LIL-FR-31) and a
  possible later loan module; interest tax withholding;
  multi-entity/group banking; treasury; FX trading.
- High availability, horizontal scaling, disaster recovery. Deployment docs
  describe a credible production *shape* (Apache + mod_wsgi), not an SLA.
- Native mobile apps. Responsive web only.

## 8. Open decisions needing the product owner's input

1. **Overdraft**: none by default (BR-03) — confirm, or set a small
   arranged limit for the current account to demonstrate the mechanics?
2. **Fees**: charge a visible external-transfer fee (BR-08) to demonstrate
   fee postings, or keep everything free and simpler?
3. **Currencies**: EUR-only through slice 3, or add GBP accounts early to
   mirror BankApiScope's UK variant?
4. **Standing orders before or after statements export (camt.053)?** Current
   roadmap order: statements in slice 2, standing orders slice 3.
5. **Demo data reset**: nightly reset, reset on deploy, or a "reset demo"
   button (with the audit trail showing it)?
6. **Public/private**: resolved 28 Dec 2026 with the Open Banking module —
   code MIT © 2026 Manvi Singh, Lilium Bank name/logo/artwork all rights
   reserved (same split as the siblings; see LICENSE/README, ADR 0006).
   Repository visibility itself is the owner's separate action.

Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

# ADR 0008 — GBP accounts and FX conversion (per-currency ledger)

Status: accepted (28 Dec 2026, Manvi's choice over direct debits,
cards and loans). Code MIT © 2026 Manvi Singh (see LICENSE); the
Lilium Bank name, logo and artwork are all rights reserved.

## Context

Slices 1–5 were EUR-only by decision ("EUR through slice 3, then
GBP"). The ledger already carried an explicit currency on every
account and posting, so multi-currency was a designed extension, not
a retrofit — but three assumptions had to break deliberately:
`post_entry` hardcoded EUR and checked only the entry total,
internal accounts existed only in EUR, and several surfaces
(external transfers, standing orders, EOD, Open Banking PIS) quietly
assumed the debtor was EUR.

## Decision

- **Currencies:** EUR and GBP accounts. GBP accounts carry a
  fictional sort code (`12-34-56`), an 8-digit account number and a
  GB IBAN (bank identifier `LILM`, mod-97 valid). Account opening
  takes `currency` (default EUR); anything else is refused.
  Lily Luu is seeded with a GBP current account, £1,200.
- **FX model (visible, deterministic):** demo mid rate EURGBP
  **0.8500** (EUR 1 = GBP 0.85), **0.5% spread** taken on the
  customer rate, **no separate conversion fee**. Rates are synthetic
  and labelled "not market data" in the API, UI and audit detail.
  EUR→GBP customer rate 0.84575; GBP→EUR is the reciprocal mid less
  the same spread.
- **Rounding:** converted and mid-value amounts round half-up to
  whole minor units (Decimal, never float). The spread posting is
  exactly `mid_value − converted`, so any rounding residual lands
  in spread income and no penny is unaccounted. Amounts converting
  to zero in the target currency are refused.
- **Postings:** one journal entry, balanced **per currency**:
  source leg Dr customer / Cr `INT-FX-POSITION-<src>`; target leg
  Dr `INT-FX-POSITION-<tgt>` at mid value, Cr customer at the
  customer rate, Cr `INT-FX-INCOME-<tgt>` the spread. The bank's
  open currency position is therefore visible in the ledger, and
  spread income is recognised immediately in the target currency.
- **Per-currency trial balance:** `post_entry` refuses any entry
  whose postings do not net to zero within each currency;
  reconciliation reports `by_currency_minor` and checks unbalanced
  entries per entry+currency. A EUR surplus can never hide a GBP
  hole.
- **Guards:** internal transfers and standing orders are
  same-currency only (`CURRENCY_MISMATCH`); external transfers,
  external standing orders, Open Banking PIS and funds confirmation
  are EUR-only and refuse GBP clearly (`CURRENCY_NOT_SUPPORTED` /
  Berlin-style format error) instead of mis-posting. GBP→GBP
  internal transfers and standing orders work. EOD interest/fee are
  EUR products: GBP accounts are excluded from the batch extract
  (the fixed-width contract carries no currency field).
- **Same rules as every transfer:** service-layer ownership,
  idempotency key with replay/conflict, funds check inside the
  `BEGIN IMMEDIATE` transaction, audit row with rate/spread detail,
  integer minor units only.

## Consequences

- Trial balance is now a per-currency statement; the single-number
  `trial_balance_minor` remains as the sum (still zero) for
  compatibility, with `trial_balance_by_currency_minor` beside it.
- FX conversions are not reversible via the ops reverse endpoint
  (internal same-currency only); correcting one is a new conversion
  back at the then-current demo rate, so the spread cost is visible
  rather than silently unwound.
- GBP external payments (sort-code/Faster-Payments-style) remain a
  later module; the refusal messages say so.
- Oracle target: `db/oracle/006_gbp_fx.sql` sketches the column
  additions; the PL/SQL posting procedure must validate
  per-currency balance (data-model §4 updated).

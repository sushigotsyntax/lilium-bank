-- Lilium Bank — GBP accounts + FX conversion (LIL-FR-32/33, ADR 0008)
-- Fictional bank, synthetic data only. Documentation sketch for the
-- Oracle target (ADR 0003); the SQLite demo adapter implements the
-- same model (additive columns, migrated in place).
-- Code MIT (c) 2026 Manvi Singh (see LICENSE); Lilium Bank
-- name/logo/artwork all rights reserved.
--
-- Model: deterministic demo mid EURGBP 0.8500, 0.5% spread on the
-- customer rate, no separate fee. One journal entry per conversion,
-- balanced PER CURRENCY via INT-FX-POSITION-<ccy> and
-- INT-FX-INCOME-<ccy> internal accounts; spread posting =
-- mid_value - converted (half-up minor units), so rounding residual
-- lands in spread income.

ALTER TABLE account ADD (sort_code VARCHAR2(8));  -- GBP only, '12-34-56' demo

ALTER TABLE transfer ADD (
    fx_mid_rate            VARCHAR2(20),  -- decimal string, never float
    fx_customer_rate       VARCHAR2(20),
    fx_spread_bps          NUMBER,
    converted_amount_minor NUMBER,
    converted_currency     CHAR(3),
    spread_minor           NUMBER
);

-- Internal chart additions (seeded idempotently by the service):
--   INT-EQUITY-GBP, INT-FX-POSITION-EUR, INT-FX-POSITION-GBP,
--   INT-FX-INCOME-EUR, INT-FX-INCOME-GBP
-- account.currency already exists; GBP customer accounts carry a GB
-- IBAN (bank identifier LILM + sort code + 8-digit account number).

-- PL/SQL posting procedure change (lilium_ledger.post_entry):
-- validate SUM(amount_minor) = 0 GROUP BY currency within the entry,
-- not merely in total; posting currency must equal account currency.

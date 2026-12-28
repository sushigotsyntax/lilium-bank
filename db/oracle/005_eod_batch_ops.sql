-- Lilium Bank — COBOL EOD batch tables (LIL-FR-31, ADR 0007)
-- Fictional bank, synthetic data only. Documentation sketch for the
-- Oracle target (ADR 0003); the SQLite demo adapter implements the
-- same model. Ops reconciliation (LIL-FR-13/27) is read-only over
-- existing tables and needs no DDL of its own.
-- Code MIT (c) 2026 Manvi Singh (see LICENSE); Lilium Bank
-- name/logo/artwork all rights reserved.
--
-- The batch program (cobol/lileod01.cbl) exchanges fixed-width files
-- with the Python core and never connects to the database; these
-- tables are the importer's record of each run. One run per
-- business date is the idempotency key (eod-<YYYY-MM-DD>).
-- INT-INTEREST-EXPENSE joins the internal chart of accounts
-- (seeded alongside INT-EQUITY/INT-SUSPENSE/INT-FEE-INCOME/
-- INT-SETTLEMENT).

CREATE TABLE batch_run (
    batch_run_id         NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    business_date        DATE          NOT NULL UNIQUE,
    engine               VARCHAR2(30)  NOT NULL
                         CHECK (engine IN ('cobol-gnucobol',
                                           'python-simulation')),
    status               VARCHAR2(20)  DEFAULT 'running' NOT NULL
                         CHECK (status IN ('running', 'completed')),
    month_end            NUMBER(1)     DEFAULT 0 NOT NULL,
    accounts_processed   NUMBER        DEFAULT 0 NOT NULL,
    interest_total_minor NUMBER        DEFAULT 0 NOT NULL,
    fee_total_minor      NUMBER        DEFAULT 0 NOT NULL,
    fee_skipped_count    NUMBER        DEFAULT 0 NOT NULL,
    input_extract        CLOB,   -- fixed-width extract as written
    output_postings      CLOB,   -- fixed-width postings as imported
    report_text          CLOB,   -- trial-balance report from batch
    correlation_id       VARCHAR2(100),
    created_at           TIMESTAMP     DEFAULT SYSTIMESTAMP NOT NULL
);

CREATE TABLE batch_run_item (
    item_id           NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_run_id      NUMBER NOT NULL REFERENCES batch_run (batch_run_id),
    account_id        NUMBER NOT NULL REFERENCES account (account_id),
    account_number    VARCHAR2(20),
    kind              VARCHAR2(20) NOT NULL
                      CHECK (kind IN ('interest', 'fee', 'fee_skipped')),
    amount_minor      NUMBER NOT NULL CHECK (amount_minor > 0),
    contra_account_id NUMBER REFERENCES account (account_id),
    journal_entry_id  NUMBER REFERENCES journal_entry (entry_id),
    reason_code       VARCHAR2(20),  -- AM04 / FROZEN on fee_skipped
    detail            VARCHAR2(500),
    CONSTRAINT batch_item_once UNIQUE (batch_run_id, account_id, kind)
);

-- Lilium Bank — slice 3 standing orders (LIL-FR-23), Oracle target DDL.
-- Fictional bank, synthetic data only. Mirrors the SQLite demo adapter's
-- logical model (ADR 0003); the batch itself is application code calling
-- the lilium_ledger posting package, so no PL/SQL scheduler is assumed.
CREATE TABLE standing_order (
  standing_order_id   NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  customer_id         NUMBER NOT NULL REFERENCES customer(customer_id),
  debtor_account_id   NUMBER NOT NULL REFERENCES account(account_id),
  creditor_account_id NUMBER REFERENCES account(account_id),
  creditor_iban       VARCHAR2(34),
  creditor_name       VARCHAR2(70),
  amount_minor        NUMBER NOT NULL CHECK (amount_minor > 0),
  currency            CHAR(3) DEFAULT 'EUR' NOT NULL,
  remittance_information VARCHAR2(140),
  frequency           VARCHAR2(10) NOT NULL
                      CHECK (frequency IN ('weekly','monthly')),
  anchor_day          NUMBER NOT NULL CHECK (anchor_day BETWEEN 1 AND 31),
  start_date          DATE NOT NULL,
  end_date            DATE,
  next_scheduled_date DATE NOT NULL,
  next_attempt_date   DATE NOT NULL,
  attempts_for_period NUMBER DEFAULT 0 NOT NULL,
  status              VARCHAR2(10) DEFAULT 'active' NOT NULL
                      CHECK (status IN ('active','cancelled','completed')),
  created_at          TIMESTAMP NOT NULL,
  updated_at          TIMESTAMP NOT NULL,
  cancelled_at        TIMESTAMP,
  CONSTRAINT so_creditor_shape CHECK (
    (creditor_account_id IS NOT NULL AND creditor_iban IS NULL)
    OR (creditor_account_id IS NULL AND creditor_iban IS NOT NULL
        AND creditor_name IS NOT NULL)),
  CONSTRAINT so_dates CHECK (end_date IS NULL OR end_date >= start_date)
);

CREATE TABLE standing_order_execution (
  execution_id      NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  standing_order_id NUMBER NOT NULL
                    REFERENCES standing_order(standing_order_id),
  scheduled_date    DATE NOT NULL,
  attempt_date      DATE NOT NULL,
  attempt_no        NUMBER NOT NULL,
  status            VARCHAR2(10) NOT NULL
                    CHECK (status IN ('executed','failed','skipped')),
  reason_code       VARCHAR2(10),
  detail            VARCHAR2(400),
  transfer_id       NUMBER REFERENCES transfer(transfer_id),
  created_at        TIMESTAMP NOT NULL
);

-- One successful execution per period, enforced in the database as well as
-- by the per-period idempotency key (so-<id>-<scheduled-date>).
CREATE UNIQUE INDEX so_one_success_per_period
  ON standing_order_execution (
    CASE WHEN status = 'executed' THEN standing_order_id END,
    CASE WHEN status = 'executed' THEN scheduled_date END);

CREATE INDEX so_due_idx
  ON standing_order (status, next_attempt_date);

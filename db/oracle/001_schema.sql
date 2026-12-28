-- Lilium Bank — Oracle DDL sketch (documentation, slice 0)
-- Fictional bank, synthetic data only. Not yet applied anywhere.
-- Target: Oracle Database. Money = integer minor units + explicit currency.
-- Code MIT (c) 2026 Manvi Singh (see LICENSE); Lilium Bank name/logo/artwork all rights reserved.

CREATE TABLE customer (
    customer_id      NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_number  VARCHAR2(20)  NOT NULL UNIQUE,
    legal_name       VARCHAR2(200) NOT NULL,
    date_of_birth    DATE          NOT NULL,
    address_line     VARCHAR2(200),
    town             VARCHAR2(100) NOT NULL,
    postcode         VARCHAR2(20),
    country_code     CHAR(2)       NOT NULL,
    email            VARCHAR2(320) NOT NULL,
    status           VARCHAR2(20)  DEFAULT 'active' NOT NULL
                     CHECK (status IN ('active','suspended','closed')),
    kyc_status       VARCHAR2(20)  DEFAULT 'pending' NOT NULL
                     CHECK (kyc_status IN ('pending','verified','rejected')),
    created_at       TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL,
    updated_at       TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL
);

CREATE TABLE kyc_check (
    kyc_check_id       NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id        NUMBER NOT NULL REFERENCES customer(customer_id),
    check_type         VARCHAR2(50) NOT NULL,
    result             VARCHAR2(20) NOT NULL
                       CHECK (result IN ('verified','rejected')),
    evidence_reference VARCHAR2(200),  -- synthetic string only
    decided_by         VARCHAR2(100) NOT NULL,
    decided_at         TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL
);

CREATE TABLE account (
    account_id            NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_number        VARCHAR2(20) NOT NULL UNIQUE,
    iban                  VARCHAR2(34) UNIQUE,  -- null for internal accounts
    bic                   VARCHAR2(11) DEFAULT 'LILMDEFFXXX' NOT NULL, -- fictional
    account_type          VARCHAR2(20) NOT NULL
                          CHECK (account_type IN ('current','savings','internal')),
    currency              CHAR(3) NOT NULL,
    status                VARCHAR2(20) DEFAULT 'open' NOT NULL
                          CHECK (status IN ('open','frozen','closed')),
    overdraft_limit_minor NUMBER(19) DEFAULT 0 NOT NULL
                          CHECK (overdraft_limit_minor >= 0),
    opened_at             TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL,
    closed_at             TIMESTAMP
    -- deliberately no balance column: balances are derived from postings
);

CREATE TABLE account_holder (
    account_id  NUMBER NOT NULL REFERENCES account(account_id),
    customer_id NUMBER NOT NULL REFERENCES customer(customer_id),
    role        VARCHAR2(20) NOT NULL
                CHECK (role IN ('primary','joint','viewer')),
    PRIMARY KEY (account_id, customer_id)
);

CREATE TABLE journal_entry (
    entry_id          NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry_type        VARCHAR2(20) NOT NULL
                      CHECK (entry_type IN
                        ('transfer','fee','reversal','opening','adjustment')),
    value_date        DATE NOT NULL,
    booking_timestamp TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL,
    correlation_id    VARCHAR2(64) NOT NULL,
    reverses_entry_id NUMBER REFERENCES journal_entry(entry_id),
    narrative         VARCHAR2(500)
);

CREATE TABLE posting (
    posting_id   NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entry_id     NUMBER NOT NULL REFERENCES journal_entry(entry_id),
    account_id   NUMBER NOT NULL REFERENCES account(account_id),
    -- signed: credit positive, debit negative; postings per entry sum to 0
    amount_minor NUMBER(19) NOT NULL CHECK (amount_minor <> 0),
    currency     CHAR(3) NOT NULL,
    sequence_no  NUMBER NOT NULL,
    UNIQUE (entry_id, sequence_no)
);
-- Insert-only for the application user; balanced-entry enforcement via the
-- lilium_ledger PL/SQL package (see docs/data-model.md section 5).

CREATE TABLE transfer (
    transfer_id              NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    transfer_type            VARCHAR2(20) NOT NULL
                             CHECK (transfer_type IN ('internal','external_sepa')),
    debtor_account_id        NUMBER NOT NULL REFERENCES account(account_id),
    creditor_account_id      NUMBER REFERENCES account(account_id),
    creditor_iban            VARCHAR2(34),
    creditor_name            VARCHAR2(200),
    amount_minor             NUMBER(19) NOT NULL CHECK (amount_minor > 0),
    currency                 CHAR(3) NOT NULL,
    remittance_information   VARCHAR2(280),
    end_to_end_reference     VARCHAR2(35),
    state                    VARCHAR2(20) NOT NULL
                             CHECK (state IN ('received','validated','held',
                               'queued','sent','settled','rejected','returned')),
    reason_code              VARCHAR2(10),
    requested_execution_date DATE,
    value_date               DATE,
    journal_entry_id         NUMBER REFERENCES journal_entry(entry_id),
    reverses_transfer_id     NUMBER REFERENCES transfer(transfer_id),
    standing_order_id        NUMBER,  -- FK added in slice 3
    correlation_id           VARCHAR2(64) NOT NULL,
    created_at               TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL,
    updated_at               TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL,
    CHECK (state NOT IN ('rejected','returned') OR reason_code IS NOT NULL)
);

CREATE TABLE idempotency_key (
    actor_id        VARCHAR2(100) NOT NULL,
    idempotency_key VARCHAR2(200) NOT NULL,
    request_hash    VARCHAR2(128) NOT NULL,
    transfer_id     NUMBER REFERENCES transfer(transfer_id),
    created_at      TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL,
    expires_at      TIMESTAMP NOT NULL,
    PRIMARY KEY (actor_id, idempotency_key)
);

CREATE TABLE audit_log (
    audit_id       NUMBER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    occurred_at    TIMESTAMP DEFAULT SYSTIMESTAMP NOT NULL,
    actor_type     VARCHAR2(20) NOT NULL
                   CHECK (actor_type IN ('customer','ops','auditor','system','tpp')),
    actor_id       VARCHAR2(100),
    action         VARCHAR2(100) NOT NULL,
    entity_type    VARCHAR2(50) NOT NULL,
    entity_id      VARCHAR2(100) NOT NULL,
    before_state   VARCHAR2(500),
    after_state    VARCHAR2(500),
    correlation_id VARCHAR2(64) NOT NULL,
    detail         CLOB  -- minimised JSON; no secrets
);
-- Insert-only: no UPDATE/DELETE grants for the application user.

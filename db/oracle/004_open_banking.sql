-- Lilium Bank — Open Banking module tables (LIL-FR-30, ADR 0006)
-- Fictional bank, synthetic data only. Documentation sketch for the Oracle
-- target (ADR 0003); the SQLite demo adapter implements the same model.
-- Code MIT (c) 2026 Manvi Singh (see LICENSE); Lilium Bank name/logo/artwork
-- all rights reserved.

CREATE TABLE tpp_client (
    client_id   VARCHAR2(100) PRIMARY KEY,
    name        VARCHAR2(200) NOT NULL,
    secret_hash VARCHAR2(64)  NOT NULL,  -- SHA-256 hex; never the secret
    roles       VARCHAR2(100) NOT NULL,  -- space-separated: ais pis cbpii
    status      VARCHAR2(20)  DEFAULT 'active' NOT NULL
                CHECK (status IN ('active', 'suspended')),
    created_at  TIMESTAMP     DEFAULT SYSTIMESTAMP NOT NULL
);

CREATE TABLE oauth_token (
    token_hash VARCHAR2(64)  PRIMARY KEY,  -- SHA-256 hex; never the token
    client_id  VARCHAR2(100) NOT NULL REFERENCES tpp_client (client_id),
    scopes     VARCHAR2(100) NOT NULL,
    expires_at TIMESTAMP     NOT NULL,
    created_at TIMESTAMP     DEFAULT SYSTIMESTAMP NOT NULL
);

CREATE TABLE ob_consent (
    consent_id        VARCHAR2(100) PRIMARY KEY,
    client_id         VARCHAR2(100) NOT NULL REFERENCES tpp_client (client_id),
    customer_id       NUMBER        NOT NULL REFERENCES customer (customer_id),
    access_accounts   CLOB          NOT NULL,  -- JSON: ["*"] or IBAN list
    recurring         NUMBER(1)     DEFAULT 0 NOT NULL,
    valid_until       TIMESTAMP     NOT NULL,
    frequency_per_day NUMBER        DEFAULT 4 NOT NULL,
    status            VARCHAR2(20)  NOT NULL
                      CHECK (status IN ('received', 'valid', 'rejected',
                                        'expired', 'terminatedByTpp')),
    sca_status        VARCHAR2(20),
    created_at        TIMESTAMP     DEFAULT SYSTIMESTAMP NOT NULL,
    updated_at        TIMESTAMP     DEFAULT SYSTIMESTAMP NOT NULL
);

CREATE TABLE ob_payment (
    payment_id        VARCHAR2(100) PRIMARY KEY,
    client_id         VARCHAR2(100) NOT NULL REFERENCES tpp_client (client_id),
    debtor_account_id NUMBER        NOT NULL REFERENCES account (account_id),
    debtor_iban       VARCHAR2(34)  NOT NULL,
    creditor_iban     VARCHAR2(34)  NOT NULL,
    creditor_name     VARCHAR2(200) NOT NULL,
    amount_minor      NUMBER        NOT NULL CHECK (amount_minor > 0),
    fee_minor         NUMBER        DEFAULT 0 NOT NULL,
    currency          VARCHAR2(3)   DEFAULT 'EUR' NOT NULL,
    remittance        VARCHAR2(500),
    status            VARCHAR2(10)  NOT NULL
                      CHECK (status IN ('RCVD', 'ACTC', 'RJCT')),
    reason_code       VARCHAR2(20),
    sca_status        VARCHAR2(20),
    transfer_id       NUMBER        REFERENCES transfer (transfer_id),
    idempotency_key   VARCHAR2(200),
    request_hash      VARCHAR2(64),
    correlation_id    VARCHAR2(100),
    created_at        TIMESTAMP     DEFAULT SYSTIMESTAMP NOT NULL,
    updated_at        TIMESTAMP     DEFAULT SYSTIMESTAMP NOT NULL,
    CONSTRAINT ob_payment_idem UNIQUE (client_id, idempotency_key)
);

-- frequencyPerDay enforcement: one counter row per consent per UTC
-- calendar day (SQLite demo adapter: ob_consent_access in db.py).
CREATE TABLE ob_consent_access (
    consent_id   VARCHAR2(100) NOT NULL REFERENCES ob_consent (consent_id),
    access_date  DATE          NOT NULL,
    access_count NUMBER        DEFAULT 0 NOT NULL
                 CHECK (access_count >= 0),
    CONSTRAINT ob_consent_access_pk PRIMARY KEY (consent_id, access_date)
);

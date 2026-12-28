-- Lilium Bank PL/SQL ledger package (Oracle target; SQLite demo adapter
-- implements identical rules in the service layer, ADR 0003).
CREATE OR REPLACE PACKAGE lilium_ledger AS
  PROCEDURE post_entry(p_entry_type VARCHAR2, p_correlation_id VARCHAR2,
                       p_narrative VARCHAR2, p_entry_id OUT NUMBER);
  FUNCTION derived_balance(p_account_id NUMBER) RETURN NUMBER;
  FUNCTION trial_balance RETURN NUMBER;
END lilium_ledger;
/
CREATE OR REPLACE PACKAGE BODY lilium_ledger AS
  PROCEDURE post_entry(p_entry_type VARCHAR2, p_correlation_id VARCHAR2,
                       p_narrative VARCHAR2, p_entry_id OUT NUMBER) IS
  BEGIN
    INSERT INTO journal_entry(entry_type, value_date, booking_timestamp,
      correlation_id, narrative)
    VALUES (p_entry_type, TRUNC(SYSDATE), SYSTIMESTAMP, p_correlation_id,
      p_narrative) RETURNING entry_id INTO p_entry_id;
    -- Caller inserts balanced postings; a deferred constraint trigger
    -- (slice 1 Oracle wiring) rejects entries whose postings <> 0.
  END;
  FUNCTION derived_balance(p_account_id NUMBER) RETURN NUMBER IS
    v NUMBER;
  BEGIN
    SELECT NVL(SUM(amount_minor),0) INTO v FROM posting
     WHERE account_id = p_account_id;
    RETURN v;
  END;
  FUNCTION trial_balance RETURN NUMBER IS
    v NUMBER;
  BEGIN
    SELECT NVL(SUM(amount_minor),0) INTO v FROM posting;
    RETURN v;  -- must always be 0
  END;
END lilium_ledger;
/

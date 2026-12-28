"""Open Banking module tests (LIL-FR-30, ADR 0006).

Traceability: consent lifecycle, AIS-from-ledger, PIS-through-ledger,
deny, expiry/terminate, idempotency replay/conflict and scope enforcement
each map to a named test here; docs/open-banking.md carries the table.
The /v1 + /oauth2/token alias test pins BankApiScope client compatibility.
"""
import json
from datetime import datetime, timedelta, timezone
from io import BytesIO

import pytest

from lilium_bank.app import create_app

BASE = "/api/v1/open-banking"
EXT_IBAN = "DE89370400440532013000"  # valid mod-97, not held at Lilium


def call(app, method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else b""
    path, _, query = path.partition("?")
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "SCRIPT_NAME": "",
           "SERVER_NAME": "t", "SERVER_PORT": "80", "QUERY_STRING": query,
           "wsgi.input": BytesIO(data),
           "wsgi.errors": __import__("sys").stderr,
           "CONTENT_LENGTH": str(len(data)),
           "CONTENT_TYPE": "application/json"}
    for k, v in (headers or {}).items():
        env["HTTP_" + k.upper().replace("-", "_")] = v
    captured = {}
    out = b"".join(app.wsgi(
        env, lambda s, h, e=None: captured.update(s=s, h={k.lower(): v for k, v in h})))
    return int(captured["s"].split()[0]), captured["h"], json.loads(out)


@pytest.fixture()
def app():
    return create_app()


@pytest.fixture()
def svc(app):
    return app.svc


def token(app, client="tpp-full-demo", secret="full-demo-secret", scope=None):
    body = {"grant_type": "client_credentials", "client_id": client,
            "client_secret": secret}
    if scope:
        body["scope"] = scope
    status, _, payload = call(app, "POST", BASE + "/oauth2/token", body)
    assert status == 200, payload
    return {"Authorization": "Bearer " + payload["access_token"]}


def lily_accounts(app):
    status, _, payload = call(app, "GET", "/api/v1/accounts",
                              headers={"X-Demo-Actor": "lily"})
    assert status == 200
    return payload["accounts"]  # [current €2,500, savings €10,000]


def valid_consent(app, auth, ibans=None, valid_until=None):
    access = ({"accounts": [{"iban": i} for i in ibans]} if ibans
              else {"allAccounts": "allAccounts"})
    body = {"access": access, "recurringIndicator": True,
            "validUntil": valid_until or (
                datetime.now(timezone.utc) + timedelta(days=90)).isoformat(),
            "frequencyPerDay": 4}
    status, _, payload = call(app, "POST", BASE + "/consents", body, auth)
    assert status == 201 and payload["consentStatus"] == "received", payload
    cid = payload["consentId"]
    status, _, payload = call(
        app, "POST", f"{BASE}/consents/{cid}/authorisations",
        {"decision": "approve"}, auth)
    assert status == 200 and payload["consentStatus"] == "valid", payload
    return cid


def payment_body(debtor_iban, creditor_iban=EXT_IBAN, amount="100.00",
                 name="Example Creditor"):
    return {"debtorAccount": {"iban": debtor_iban},
            "creditorAccount": {"iban": creditor_iban},
            "creditorName": name,
            "instructedAmount": {"currency": "EUR", "amount": amount},
            "remittanceInformationUnstructured": "OB test payment"}


# ---- auth / scopes ----------------------------------------------------

def test_token_issue_bad_secret_and_scope_escalation(app):
    status, _, payload = call(app, "POST", BASE + "/oauth2/token", {
        "grant_type": "client_credentials", "client_id": "tpp-ais-demo",
        "client_secret": "wrong"})
    assert status == 401
    assert payload["tppMessages"][0]["code"] == "UNAUTHORISED"
    # AIS-only TPP asking for pis scope is refused at the token endpoint.
    status, _, payload = call(app, "POST", BASE + "/oauth2/token", {
        "grant_type": "client_credentials", "client_id": "tpp-ais-demo",
        "client_secret": "ais-demo-secret", "scope": "ais pis"})
    assert status == 403
    assert payload["tppMessages"][0]["code"] == "SERVICE_BLOCKED"
    status, _, payload = call(app, "GET", BASE + "/accounts")
    assert status == 401 and payload["tppMessages"][0]["code"] == "UNAUTHORISED"


def test_scope_enforcement_ais_cannot_pay_pis_cannot_read(app):
    ais = token(app, "tpp-ais-demo", "ais-demo-secret")
    pis = token(app, "tpp-pis-demo", "pis-demo-secret")
    debtor = lily_accounts(app)[0]["iban"]
    status, _, payload = call(
        app, "POST", BASE + "/payments/sepa-credit-transfers",
        payment_body(debtor), ais)
    assert status == 403
    assert payload["tppMessages"][0]["code"] == "SERVICE_BLOCKED"
    status, _, payload = call(app, "POST", BASE + "/consents",
                              {"access": {"allAccounts": "allAccounts"}}, pis)
    assert status == 403
    assert payload["tppMessages"][0]["code"] == "SERVICE_BLOCKED"


# ---- consent + AIS ------------------------------------------------------

def test_consent_flow_and_ais_balances_from_ledger(app, svc):
    auth = token(app)
    cid = valid_consent(app, auth)
    status, _, payload = call(app, "GET", f"{BASE}/consents/{cid}/status",
                              headers=auth)
    assert payload == {"consentStatus": "valid"}
    status, _, payload = call(app, "GET", BASE + "/accounts",
                              headers={**auth, "Consent-ID": cid})
    assert status == 200
    accounts = payload["accounts"]
    assert [a["ownerName"] for a in accounts] == ["Lily Luu"] * 3  # EUR current/savings + GBP (slice 6)
    assert all(a["bic"] == "LILMDEFFXXX" for a in accounts)
    rid = accounts[0]["resourceId"]
    status, _, payload = call(app, "GET", f"{BASE}/accounts/{rid}/balances",
                              headers={**auth, "Consent-ID": cid})
    booked = payload["balances"][0]
    assert booked["balanceType"] == "closingBooked"
    assert booked["balanceAmount"] == {"currency": "EUR", "amount": "2500.00"}
    # AIS reads the real ledger: a core transfer moves the AIS balance.
    core = lily_accounts(app)
    status, _, _ = call(app, "POST", "/api/v1/transfers/internal", {
        "debtor_account_id": core[0]["account_id"],
        "creditor_account_id": core[1]["account_id"], "amount_minor": 12345},
        {"X-Demo-Actor": "lily", "Idempotency-Key": "ob-ais-proof"})
    assert status == 201
    status, _, payload = call(app, "GET", f"{BASE}/accounts/{rid}/balances",
                              headers={**auth, "Consent-ID": cid})
    assert payload["balances"][0]["balanceAmount"]["amount"] == "2376.55"
    assert svc.trial_balance() == 0


def test_ais_transactions_derived_from_postings(app):
    auth = token(app)
    cid = valid_consent(app, auth)
    rid = str(lily_accounts(app)[0]["account_id"])
    status, _, payload = call(
        app, "GET", f"{BASE}/accounts/{rid}/transactions?page=1&pageSize=10",
        headers={**auth, "Consent-ID": cid})
    assert status == 200 and payload["total"] >= 1
    opening = payload["transactions"]["booked"][-1]
    assert opening["transactionAmount"]["amount"] == "2500.00"
    assert opening["creditDebitIndicator"] == "CRDT"
    assert payload["transactions"]["pending"] == []


def test_consent_scoped_to_one_account(app):
    auth = token(app)
    core = lily_accounts(app)
    cid = valid_consent(app, auth, ibans=[core[0]["iban"]])
    status, _, payload = call(app, "GET", BASE + "/accounts",
                              headers={**auth, "Consent-ID": cid})
    assert [a["iban"] for a in payload["accounts"]] == [core[0]["iban"]]
    # The savings account is outside consent: same shape as not-found.
    status, _, payload = call(
        app, "GET", f"{BASE}/accounts/{core[1]['account_id']}/balances",
        headers={**auth, "Consent-ID": cid})
    assert status == 404
    assert payload["tppMessages"][0]["code"] == "RESOURCE_UNKNOWN"
    # Unknown PSU IBAN in access is refused at consent creation.
    status, _, payload = call(app, "POST", BASE + "/consents", {
        "access": {"accounts": [{"iban": EXT_IBAN}]}}, auth)
    assert status == 400
    assert payload["tppMessages"][0]["code"] == "FORMAT_ERROR"


def test_sca_deny_rejects_consent_and_blocks_ais(app):
    auth = token(app)
    status, _, payload = call(app, "POST", BASE + "/consents",
                              {"access": {"allAccounts": "allAccounts"}}, auth)
    cid = payload["consentId"]
    status, _, payload = call(
        app, "POST", f"{BASE}/consents/{cid}/authorisations",
        {"decision": "deny"}, auth)
    assert payload["consentStatus"] == "rejected"
    assert payload["scaStatus"] == "failed"
    status, _, payload = call(app, "GET", BASE + "/accounts",
                              headers={**auth, "Consent-ID": cid})
    assert status == 403
    assert payload["tppMessages"][0]["code"] == "CONSENT_INVALID"


def test_consent_expiry_and_termination(app):
    auth = token(app)
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    status, _, payload = call(app, "POST", BASE + "/consents", {
        "access": {"allAccounts": "allAccounts"}, "validUntil": past}, auth)
    cid = payload["consentId"]
    status, _, payload = call(
        app, "POST", f"{BASE}/consents/{cid}/authorisations",
        {"decision": "approve"}, auth)
    assert payload["consentStatus"] == "expired"
    status, _, payload = call(app, "GET", BASE + "/accounts",
                              headers={**auth, "Consent-ID": cid})
    assert status == 403
    # Termination by TPP.
    cid = valid_consent(app, auth)
    status, _, payload = call(app, "DELETE", f"{BASE}/consents/{cid}",
                              headers=auth)
    assert payload == {"consentStatus": "terminatedByTpp"}
    status, _, payload = call(app, "GET", BASE + "/accounts",
                              headers={**auth, "Consent-ID": cid})
    assert status == 403
    assert payload["tppMessages"][0]["code"] == "CONSENT_INVALID"


# ---- PIS ----------------------------------------------------------------

def test_pis_external_moves_balance_plus_fee(app, svc):
    auth = token(app)
    core = lily_accounts(app)
    status, _, payload = call(
        app, "POST", BASE + "/payments/sepa-credit-transfers",
        payment_body(core[0]["iban"], amount="100.00"),
        {**auth, "Idempotency-Key": "pis-ext-1"})
    assert status == 201 and payload["transactionStatus"] == "RCVD"
    assert payload["feeAmount"] == {"currency": "EUR", "amount": "0.50"}
    pid = payload["paymentId"]
    status, _, payload = call(
        app, "POST",
        f"{BASE}/payments/sepa-credit-transfers/{pid}/authorisations",
        {"decision": "approve"}, auth)
    assert status == 200 and payload["transactionStatus"] == "ACTC"
    assert payload["transferState"] == "queued"  # external leg, core lifecycle
    assert svc.balance(core[0]["account_id"]) == 250000 - 10000 - 50
    fee_acct = svc.internal_account("INT-FEE-INCOME")["account_id"]
    assert svc.balance(fee_acct) == 50
    assert svc.trial_balance() == 0
    status, _, payload = call(
        app, "GET", f"{BASE}/payments/sepa-credit-transfers/{pid}/status",
        headers=auth)
    assert payload == {"transactionStatus": "ACTC"}


def test_pis_internal_creditor_no_fee(app, svc):
    auth = token(app)
    core = lily_accounts(app)
    status, _, payload = call(
        app, "POST", BASE + "/payments/sepa-credit-transfers",
        payment_body(core[0]["iban"], creditor_iban=core[1]["iban"],
                     amount="25.00", name="Lily Luu"), auth)
    assert payload["feeMinor"] == 0
    pid = payload["paymentId"]
    status, _, payload = call(
        app, "POST",
        f"{BASE}/payments/sepa-credit-transfers/{pid}/authorisations",
        {"decision": "approve"}, auth)
    assert payload["transactionStatus"] == "ACTC"
    assert payload["transferState"] == "settled"
    assert svc.balance(core[0]["account_id"]) == 250000 - 2500
    assert svc.balance(core[1]["account_id"]) == 1000000 + 2500
    assert svc.trial_balance() == 0


def test_pis_deny_and_insufficient_funds_rjct(app, svc):
    auth = token(app)
    core = lily_accounts(app)
    # Deny: RJCT, nothing posts.
    status, _, payload = call(
        app, "POST", BASE + "/payments/sepa-credit-transfers",
        payment_body(core[0]["iban"], amount="10.00"), auth)
    pid = payload["paymentId"]
    status, _, payload = call(
        app, "POST",
        f"{BASE}/payments/sepa-credit-transfers/{pid}/authorisations",
        {"decision": "deny"}, auth)
    assert payload["transactionStatus"] == "RJCT"
    assert svc.balance(core[0]["account_id"]) == 250000
    # Insufficient incl. fee: RJCT + AM04 + tppMessages warning, no posting.
    status, _, payload = call(
        app, "POST", BASE + "/payments/sepa-credit-transfers",
        payment_body(core[0]["iban"], amount="2499.75"), auth)
    pid = payload["paymentId"]
    status, _, payload = call(
        app, "POST",
        f"{BASE}/payments/sepa-credit-transfers/{pid}/authorisations",
        {"decision": "approve"}, auth)
    assert status == 200 and payload["transactionStatus"] == "RJCT"
    assert payload["reasonCode"] == "AM04"
    assert payload["tppMessages"][0]["code"] == "INSUFFICIENT_FUNDS"
    assert svc.balance(core[0]["account_id"]) == 250000
    assert svc.trial_balance() == 0


def test_pis_idempotency_replay_conflict_and_double_authorise(app, svc):
    auth = token(app)
    core = lily_accounts(app)
    headers = {**auth, "Idempotency-Key": "pis-idem-1"}
    body = payment_body(core[0]["iban"], amount="40.00")
    s1, _, p1 = call(app, "POST", BASE + "/payments/sepa-credit-transfers",
                     body, headers)
    s2, _, p2 = call(app, "POST", BASE + "/payments/sepa-credit-transfers",
                     body, headers)
    assert (s1, s2) == (201, 201) and p1["paymentId"] == p2["paymentId"]
    s3, _, p3 = call(app, "POST", BASE + "/payments/sepa-credit-transfers",
                     payment_body(core[0]["iban"], amount="41.00"), headers)
    assert s3 == 409
    assert p3["tppMessages"][0]["code"] == "IDEMPOTENCY_CONFLICT"
    pid = p1["paymentId"]
    call(app, "POST",
         f"{BASE}/payments/sepa-credit-transfers/{pid}/authorisations",
         {"decision": "approve"}, auth)
    status, _, payload = call(
        app, "POST",
        f"{BASE}/payments/sepa-credit-transfers/{pid}/authorisations",
        {"decision": "approve"}, auth)
    assert status == 409
    assert payload["tppMessages"][0]["code"] == "PAYMENT_NOT_AUTHORISABLE"
    assert svc.balance(core[0]["account_id"]) == 250000 - 4000 - 50  # once


def test_pis_validation_errors(app):
    auth = token(app)
    core = lily_accounts(app)
    status, _, payload = call(
        app, "POST", BASE + "/payments/sepa-credit-transfers",
        payment_body(EXT_IBAN), auth)  # debtor not held at Lilium
    assert status == 422
    assert payload["tppMessages"][0]["code"] == "RESOURCE_UNKNOWN"
    status, _, payload = call(
        app, "POST", BASE + "/payments/sepa-credit-transfers",
        payment_body(core[0]["iban"], creditor_iban="DE00INVALID"), auth)
    assert status == 400
    assert payload["tppMessages"][0]["code"] == "FORMAT_ERROR"
    bad = payment_body(core[0]["iban"])
    bad["instructedAmount"] = {"currency": "EUR", "amount": 10.5}  # float
    status, _, payload = call(
        app, "POST", BASE + "/payments/sepa-credit-transfers", bad, auth)
    assert status == 400


# ---- compatibility + cross-cutting ---------------------------------------

def test_bankapiscope_alias_paths_and_funds_confirmation(app):
    """BankApiScope's client calls /oauth2/token and /v1/... with
    X-Request-ID; those exact shapes must work against Lilium."""
    status, headers, payload = call(app, "POST", "/oauth2/token", {
        "grant_type": "client_credentials", "client_id": "tpp-pis-demo",
        "client_secret": "pis-demo-secret"},
        {"X-Request-ID": "corr-123"})
    assert status == 200 and headers["x-request-id"] == "corr-123"
    assert headers["x-correlation-id"] == "corr-123"
    auth = {"Authorization": "Bearer " + payload["access_token"]}
    core = lily_accounts(app)
    status, _, payload = call(app, "POST", "/v1/funds-confirmations", {
        "account": {"iban": core[0]["iban"]},
        "instructedAmount": {"currency": "EUR", "amount": "2000.00"}}, auth)
    assert payload == {"fundsAvailable": True}
    status, _, payload = call(app, "POST", "/v1/funds-confirmations", {
        "account": {"iban": core[0]["iban"]},
        "instructedAmount": {"currency": "EUR", "amount": "3000.00"}}, auth)
    assert payload == {"fundsAvailable": False}


def test_correlation_id_echoed_in_error_body(app):
    status, headers, payload = call(
        app, "GET", BASE + "/accounts",
        headers={"X-Correlation-ID": "trace-me"})
    assert status == 401
    assert headers["x-correlation-id"] == "trace-me"
    assert payload["correlationId"] == "trace-me"
    assert payload["tppMessages"][0]["category"] == "ERROR"


def test_demo_reset_reseeds_tpp_registry(app):
    auth = token(app)
    cid = valid_consent(app, auth)
    call(app, "POST", "/api/v1/demo/reset", {},
         {"X-Demo-Actor": "ops"})
    # Old consent/token gone with the reset; registry reseeded, flow works.
    status, _, _ = call(app, "GET", f"{BASE}/consents/{cid}/status",
                        headers=auth)
    assert status == 401
    auth = token(app)
    assert valid_consent(app, auth)

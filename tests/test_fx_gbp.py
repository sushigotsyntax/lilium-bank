"""GBP accounts + FX conversion (slice 6, LIL-FR-32/33, ADR 0008).

Model under test: deterministic demo mid EURGBP 0.8500, 0.5% spread
on the customer rate, no separate fee; converted/mid amounts round
half-up to minor units and the spread posting is exactly
mid_value - converted, so rounding residual lands in spread income.
"""
import json
from io import BytesIO

import pytest

from lilium_bank.app import create_app
from lilium_bank.errors import BankError
from lilium_bank.iban import make_gb_iban, valid_iban
from lilium_bank.seed import seed
from lilium_bank.service import fx_quote

LILY = {"X-Demo-Actor": "lily"}
OPS = {"X-Demo-Actor": "ops"}


def call(app, method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else b""
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "SCRIPT_NAME": "",
           "SERVER_NAME": "t", "SERVER_PORT": "80",
           "wsgi.input": BytesIO(data),
           "wsgi.errors": __import__("sys").stderr,
           "CONTENT_LENGTH": str(len(data)),
           "CONTENT_TYPE": "application/json"}
    if "?" in path:
        env["PATH_INFO"], env["QUERY_STRING"] = path.split("?", 1)
    for k, v in (headers or {}).items():
        env["HTTP_" + k.upper().replace("-", "_")] = v
    status = {}
    out = b"".join(app.wsgi(env, lambda s, h, e=None: status.update(s=s)))
    return int(status["s"].split()[0]), out


@pytest.fixture()
def app():
    return create_app()


@pytest.fixture()
def svc(app):
    return app.svc


def lily(app):
    s, b = call(app, "GET", "/api/v1/accounts", headers=LILY)
    assert s == 200
    accts = json.loads(b)["accounts"]
    eur = [a for a in accts if a["currency"] == "EUR"]
    gbp = [a for a in accts if a["currency"] == "GBP"]
    return eur[0], eur[1], gbp[0]


# ---- GBP account shape ---------------------------------------------------

def test_gbp_seed_account_shape_and_balance(app, svc):
    _, _, gbp = lily(app)
    assert gbp["sort_code"] == "12-34-56"
    assert len(gbp["account_number"]) == 8
    assert gbp["iban"].startswith("GB") and len(gbp["iban"]) == 22
    assert valid_iban(gbp["iban"])
    assert gbp["balance"] == {"amount_minor": 120000, "currency": "GBP"}
    assert svc.trial_balance_by_currency() == {"EUR": 0, "GBP": 0}


def test_gb_iban_generation():
    iban = make_gb_iban("00001003")
    assert iban == "GB06LILM12345600001003" and valid_iban(iban)


def test_open_account_currency_validation(app, svc):
    s, b = call(app, "POST", "/api/v1/accounts",
                {"customer_id": 1, "account_type": "savings",
                 "currency": "GBP"}, headers=LILY)
    assert s == 201
    acct = json.loads(b)
    assert acct["currency"] == "GBP" and acct["sort_code"] == "12-34-56"
    assert valid_iban(acct["iban"])
    s, b = call(app, "POST", "/api/v1/accounts",
                {"customer_id": 1, "account_type": "current",
                 "currency": "USD"}, headers=LILY)
    assert s == 400
    assert json.loads(b)["error"]["code"] == "VALIDATION_FAILED"


# ---- quote maths ---------------------------------------------------------

def test_quote_eur_to_gbp_exact():
    q = fx_quote("EUR", "GBP", 10000)          # EUR 100.00
    assert q["mid_rate"] == "0.85000000"
    assert q["customer_rate"] == "0.84575000"  # mid less 0.5%
    assert q["mid_value_minor"] == 8500
    assert q["converted_amount_minor"] == 8458  # 8457.5 half-up
    assert q["spread_minor"] == 42 and q["fee_minor"] == 0


def test_quote_gbp_to_eur_exact():
    q = fx_quote("GBP", "EUR", 10000)          # GBP 100.00
    assert q["mid_value_minor"] == 11765       # 100/0.85 = 117.647...
    assert q["converted_amount_minor"] == 11706
    assert q["spread_minor"] == 59


def test_quote_half_penny_rounds_half_up():
    # EUR 20.00 * 0.84575 = GBP 16.915 exactly: half penny rounds up.
    q = fx_quote("EUR", "GBP", 2000)
    assert q["converted_amount_minor"] == 1692
    assert q["spread_minor"] == 1700 - 1692


def test_quote_tiny_and_invalid():
    assert fx_quote("EUR", "GBP", 1)["converted_amount_minor"] == 1
    with pytest.raises(BankError):
        fx_quote("EUR", "EUR", 100)
    with pytest.raises(BankError):
        fx_quote("EUR", "USD", 100)
    with pytest.raises(BankError):
        fx_quote("EUR", "GBP", 0)


# ---- conversion postings -------------------------------------------------

def test_fx_convert_eur_gbp_balances_and_trial(app, svc):
    cur, _, gbp = lily(app)
    t, replayed = svc.fx_convert(cur["account_id"], gbp["account_id"],
                                 10000, "", ("customer", 1), "fx-a", "c")
    assert not replayed and t["transfer_type"] == "fx_conversion"
    assert t["converted_amount"] == {"amount_minor": 8458,
                                     "currency": "GBP"}
    assert t["fx"]["spread"] == {"amount_minor": 42, "currency": "GBP"}
    assert svc.balance(cur["account_id"]) == 240000
    assert svc.balance(gbp["account_id"]) == 128458
    assert svc.trial_balance_by_currency() == {"EUR": 0, "GBP": 0}
    income = svc.internal_account("INT-FX-INCOME-GBP")
    assert svc.balance(income["account_id"]) == 42


def test_fx_convert_gbp_eur_and_round_trip_cost(app, svc):
    cur, _, gbp = lily(app)
    svc.fx_convert(cur["account_id"], gbp["account_id"], 10000, "",
                   ("customer", 1), "fx-b1", "c")
    t, _ = svc.fx_convert(gbp["account_id"], cur["account_id"], 8458, "",
                          ("customer", 1), "fx-b2", "c")
    assert t["converted_amount"]["amount_minor"] == 9901
    # Round trip EUR 100 -> GBP 84.58 -> EUR 99.01: spread both ways.
    assert svc.balance(cur["account_id"]) == 249901
    assert svc.balance(gbp["account_id"]) == 120000
    assert svc.trial_balance_by_currency() == {"EUR": 0, "GBP": 0}


def test_fx_idempotent_replay_no_double_conversion(app, svc):
    cur, _, gbp = lily(app)
    t1, r1 = svc.fx_convert(cur["account_id"], gbp["account_id"], 5000,
                            "", ("customer", 1), "fx-same", "c")
    t2, r2 = svc.fx_convert(cur["account_id"], gbp["account_id"], 5000,
                            "", ("customer", 1), "fx-same", "c")
    assert not r1 and r2 and t1["transfer_id"] == t2["transfer_id"]
    assert svc.balance(gbp["account_id"]) == 120000 + 4229


def test_fx_insufficient_funds_and_ownership(app, svc):
    cur, _, gbp = lily(app)
    with pytest.raises(BankError) as e:
        svc.fx_convert(gbp["account_id"], cur["account_id"], 999999, "",
                       ("customer", 1), "fx-big", "c")
    assert e.value.code == "INSUFFICIENT_FUNDS"
    # Another customer's GBP account cannot be debited (404 shape).
    other = svc.create_customer("Other Person", "o@example.invalid",
                                ("ops", "t"), "c")
    svc.kyc_decision(other["customer_id"], "verified", ("ops", "t"), "c")
    theirs = svc.open_account(other["customer_id"], "current",
                              ("ops", "t"), "c", currency="GBP")
    with pytest.raises(BankError) as e:
        svc.fx_convert(theirs["account_id"], cur["account_id"], 100, "",
                       ("customer", 1), "fx-theft", "c")
    assert e.value.status == 404


def test_fx_api_and_quote_endpoint(app, svc):
    cur, _, gbp = lily(app)
    s, b = call(app, "GET",
                "/api/v1/fx/quote?from_currency=EUR&to_currency=GBP"
                "&amount_minor=10000", headers=LILY)
    assert s == 200 and json.loads(b)["converted_amount_minor"] == 8458
    s, b = call(app, "POST", "/api/v1/transfers/fx",
                {"debtor_account_id": cur["account_id"],
                 "creditor_account_id": gbp["account_id"],
                 "amount_minor": 10000},
                {**LILY, "Idempotency-Key": "fx-api"})
    assert s == 201
    body = json.loads(b)
    assert body["converted_amount"]["amount_minor"] == 8458
    assert body["fx"]["customer_rate"] == "0.84575000"


# ---- currency guards on existing surfaces --------------------------------

def test_internal_transfer_currency_mismatch_rejected(app, svc):
    cur, _, gbp = lily(app)
    s, b = call(app, "POST", "/api/v1/transfers/internal",
                {"debtor_account_id": cur["account_id"],
                 "creditor_account_id": gbp["account_id"],
                 "amount_minor": 1000},
                {**LILY, "Idempotency-Key": "mm1"})
    assert s == 422
    assert json.loads(b)["error"]["code"] == "CURRENCY_MISMATCH"
    assert svc.balance(gbp["account_id"]) == 120000


def test_gbp_external_and_so_rejections(app, svc):
    cur, _, gbp = lily(app)
    with pytest.raises(BankError) as e:
        svc.external_transfer(gbp["account_id"],
                              "DE44500105175407324931", "Someone", 1000,
                              "", ("customer", 1), "ext-gbp", "c")
    assert e.value.code == "CURRENCY_NOT_SUPPORTED"
    with pytest.raises(BankError) as e:
        svc.create_standing_order(
            1, cur["account_id"], 1000, "monthly", "2027-01-01",
            ("customer", 1), "c", creditor_id=gbp["account_id"])
    assert e.value.code == "CURRENCY_MISMATCH"
    with pytest.raises(BankError) as e:
        svc.create_standing_order(
            1, gbp["account_id"], 1000, "monthly", "2027-01-01",
            ("customer", 1), "c",
            creditor_iban="DE44500105175407324931",
            creditor_name="Someone")
    assert e.value.code == "CURRENCY_NOT_SUPPORTED"


def test_gbp_internal_standing_order_same_currency_ok(app, svc):
    _, _, gbp = lily(app)
    gbp2 = svc.open_account(1, "savings", ("customer", 1), "c",
                            currency="GBP")
    so = svc.create_standing_order(
        1, gbp["account_id"], 1000, "monthly", "2027-01-01",
        ("customer", 1), "c", creditor_id=gbp2["account_id"])
    assert so["currency"] == "GBP"
    assert so["amount"] == {"amount_minor": 1000, "currency": "GBP"}


def test_gbp_statement_currency_and_camt(app, svc):
    cur, _, gbp = lily(app)
    svc.fx_convert(cur["account_id"], gbp["account_id"], 10000, "",
                   ("customer", 1), "fx-stmt", "c")
    stmt = svc.statement(gbp["account_id"])
    assert stmt["currency"] == "GBP"
    assert stmt["closing_balance_minor"] == 128458
    assert stmt["balance_proof"]["holds"]
    xml = svc.statement_camt053(gbp["account_id"])
    assert 'Ccy="GBP"' in xml and "1284.58" in xml


def test_reconciliation_per_currency_trial_balance(app, svc):
    cur, _, gbp = lily(app)
    svc.fx_convert(cur["account_id"], gbp["account_id"], 10000, "",
                   ("customer", 1), "fx-rec", "c")
    report = svc.reconciliation_report()
    assert report["currencies"] == ["EUR", "GBP"]
    assert report["trial_balance"]["by_currency_minor"] == {
        "EUR": 0, "GBP": 0}
    assert report["trial_balance"]["balanced"] is True
    assert report["healthy"] is True
    fx_income = [a for a in report["internal_accounts"]
                 if a["account_number"] == "INT-FX-INCOME-GBP"][0]
    assert fx_income["balance_minor"] == 42
    assert fx_income["currency"] == "GBP"


def test_eod_excludes_gbp_accounts(app, svc):
    _, _, gbp = lily(app)
    run = svc.run_eod_batch("2026-12-31", ("ops", "t"), "c")
    # Month-end fee hits EUR current only; GBP balance untouched.
    assert svc.balance(gbp["account_id"]) == 120000
    assert run["accounts_processed"] == 2
    assert svc.trial_balance_by_currency() == {"EUR": 0, "GBP": 0}


def test_reset_restores_gbp_seed(app, svc):
    cur, _, gbp = lily(app)
    svc.fx_convert(cur["account_id"], gbp["account_id"], 10000, "",
                   ("customer", 1), "fx-reset", "c")
    s, _ = call(app, "POST", "/api/v1/demo/reset", {}, headers=OPS)
    assert s == 200
    _, _, gbp2 = lily(app)
    assert gbp2["balance"]["amount_minor"] == 120000
    assert svc.trial_balance_by_currency() == {"EUR": 0, "GBP": 0}


def test_open_banking_ais_gbp_and_pis_eur_only(app, svc):
    from lilium_bank.open_banking import (OBError, OpenBankingService,
                                         SEEDED_TPPS)
    ob = OpenBankingService(svc)
    client_id, secret = next(t[:2] for t in SEEDED_TPPS
                             if t[0] == "tpp-full-demo")
    tok = ob.issue_token(client_id, secret, "client_credentials",
                         "ais pis", "c")
    token = ob.authenticate("Bearer " + tok["access_token"], "ais", "pis")
    consent = ob.create_consent(
        token, {"access": {"allAccounts": "allAccounts"},
                "recurringIndicator": True, "frequencyPerDay": 10}, "c")
    ob.authorise_consent(token, consent["consentId"], "approve", "c")
    accounts = ob.ais_accounts(token, consent["consentId"], "c")["accounts"]
    gbp_view = [a for a in accounts if a["currency"] == "GBP"]
    assert len(gbp_view) == 1 and gbp_view[0]["iban"].startswith("GB")
    bal = ob.ais_balances(token, consent["consentId"],
                          gbp_view[0]["resourceId"], "c")
    assert bal["balances"][0]["balanceAmount"] == {
        "currency": "GBP", "amount": "1200.00"}
    with pytest.raises(OBError):
        ob.initiate_payment(token, {
            "debtorAccount": {"iban": gbp_view[0]["iban"]},
            "creditorAccount": {"iban": "DE44500105175407324931"},
            "creditorName": "Someone",
            "instructedAmount": {"currency": "EUR", "amount": "10.00"}},
            "pis-gbp", "c")

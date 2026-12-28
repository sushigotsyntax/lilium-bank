"""Regression tests for the Dec 2026 code-review fixes.

Each test names the claim it pins: account-opening role/overdraft
rules, web-form debtor ownership, ops-only settle/return/reverse,
transfer atomicity, overspend race, requirements.txt format,
ops-only demo reset, frequencyPerDay enforcement, Decimal money
parsing, unhandled-exception hardening (the live 502), and the
follow-ups: transfer-read ownership and ops/system-only
standing-order run-due.
"""
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

import pytest

from lilium_bank.app import create_app, parse_money_minor
from lilium_bank.errors import BankError
from lilium_bank.service import MAX_OVERDRAFT_LIMIT_MINOR

LILY = {"X-Demo-Actor": "lily"}
OPS = {"X-Demo-Actor": "ops"}
EXT_IBAN = "DE89370400440532013000"


def call(app, method, path, body=None, headers=None, form=None):
    if form is not None:
        data = urlencode(form).encode()
        ctype = "application/x-www-form-urlencoded"
    else:
        data = json.dumps(body).encode() if body is not None else b""
        ctype = "application/json"
    path, _, query = path.partition("?")
    env = {"REQUEST_METHOD": method, "PATH_INFO": path, "SCRIPT_NAME": "",
           "SERVER_NAME": "t", "SERVER_PORT": "80", "QUERY_STRING": query,
           "wsgi.input": BytesIO(data),
           "wsgi.errors": __import__("sys").stderr,
           "CONTENT_LENGTH": str(len(data)), "CONTENT_TYPE": ctype}
    for k, v in (headers or {}).items():
        env["HTTP_" + k.upper().replace("-", "_")] = v
    captured = {}
    out = b"".join(app.wsgi(
        env, lambda s, h, e=None: captured.update(
            s=s, h={k.lower(): v for k, v in h})))
    return int(captured["s"].split()[0]), captured["h"], out


@pytest.fixture()
def app():
    return create_app()


@pytest.fixture()
def svc(app):
    return app.svc


def lily_accounts(app):
    status, _, body = call(app, "GET", "/api/v1/accounts", headers=LILY)
    assert status == 200
    return json.loads(body)["accounts"]


def verified_customer(svc, name="Other Person"):
    c = svc.create_customer(name, "other@example.invalid", ("ops", "t"), "c")
    svc.kyc_decision(c["customer_id"], "verified", ("ops", "t"), "c")
    return c


# ---- claim 2: account opening role / overdraft ----------------------

def test_customer_opens_own_account_default_no_overdraft(app, svc):
    status, _, body = call(app, "POST", "/api/v1/accounts",
                           {"customer_id": 1, "account_type": "current"}, LILY)
    assert status == 201
    assert json.loads(body)["overdraft_limit_minor"] == 0


def test_customer_cannot_grant_self_overdraft_or_open_for_others(app, svc):
    other = verified_customer(svc)
    status, _, body = call(
        app, "POST", "/api/v1/accounts",
        {"customer_id": 1, "account_type": "current",
         "overdraft_limit_minor": 10000}, LILY)
    assert status == 403
    assert json.loads(body)["error"]["code"] == "FORBIDDEN"
    status, _, _ = call(app, "POST", "/api/v1/accounts",
                        {"customer_id": other["customer_id"],
                         "account_type": "current"}, LILY)
    assert status == 403
    # Same rules in the service layer, not only in app.py.
    with pytest.raises(BankError) as exc:
        svc.open_account(1, "current", ("customer", 1), "c",
                         overdraft_limit_minor=100)
    assert exc.value.status == 403
    with pytest.raises(BankError):
        svc.open_account(other["customer_id"], "current",
                         ("customer", 1), "c")


def test_ops_overdraft_bounds(app, svc):
    other = verified_customer(svc)
    acct = svc.open_account(other["customer_id"], "current", ("ops", "t"),
                            "c", overdraft_limit_minor=MAX_OVERDRAFT_LIMIT_MINOR)
    assert acct["overdraft_limit_minor"] == MAX_OVERDRAFT_LIMIT_MINOR
    for bad in (-1, MAX_OVERDRAFT_LIMIT_MINOR + 1, 10.5, True, "100"):
        with pytest.raises(BankError) as exc:
            svc.open_account(other["customer_id"], "current",
                             ("ops", "t"), "c", overdraft_limit_minor=bad)
        assert exc.value.status == 400, bad
    status, _, _ = call(
        app, "POST", "/api/v1/accounts",
        {"customer_id": other["customer_id"], "account_type": "current",
         "overdraft_limit_minor": 999999999}, OPS)
    assert status == 400


# ---- claim 3: debtor ownership, web form and service ----------------

def test_web_transfer_form_checks_debtor_ownership(app, svc):
    other = verified_customer(svc)
    theirs = svc.open_account(other["customer_id"], "current",
                              ("ops", "t"), "c")
    mine = lily_accounts(app)
    # Fund the other account so only ownership can stop the debit.
    svc.internal_transfer(mine[0]["account_id"], theirs["account_id"],
                          5000, "fund", ("ops", "t"), "fund-1", "c")
    status, _, body = call(
        app, "POST", "/transfer", headers=LILY,
        form={"kind": "internal", "debtor": theirs["account_id"],
              "creditor": mine[0]["account_id"], "amount": "10.00",
              "idem": "web-steal"})
    assert status == 200  # form re-renders with an error, no crash
    assert b"not found" in body.lower()
    assert svc.balance(theirs["account_id"]) == 5000
    assert svc.trial_balance() == 0
    # Service layer: customer debiting another's account is refused.
    with pytest.raises(BankError) as exc:
        svc.internal_transfer(theirs["account_id"], mine[0]["account_id"],
                              100, "x", ("customer", 1), "svc-steal", "c")
    assert exc.value.status == 404
    with pytest.raises(BankError):
        svc.external_transfer(theirs["account_id"], EXT_IBAN, "X", 100,
                              "x", ("customer", 1), "svc-steal-2", "c")
    # Ops remains exempt, matching the API's long-standing behaviour.
    t, _ = svc.internal_transfer(theirs["account_id"],
                                 mine[0]["account_id"], 100, "ops",
                                 ("ops", "t"), "ops-ok", "c")
    assert t["state"] == "settled"


def test_web_transfer_own_account_still_works(app, svc):
    mine = lily_accounts(app)
    status, _, body = call(
        app, "POST", "/transfer", headers=LILY,
        form={"kind": "internal", "debtor": mine[0]["account_id"],
              "creditor": mine[1]["account_id"], "amount": "12.34",
              "idem": "web-ok"})
    assert status == 200
    assert svc.balance(mine[0]["account_id"]) == 250000 - 1234


# ---- claim 4: settle / return / reverse are ops-only -----------------

def test_settle_return_reverse_require_ops(app, svc):
    mine = lily_accounts(app)
    status, _, body = call(
        app, "POST", "/api/v1/transfers/external",
        {"debtor_account_id": mine[0]["account_id"],
         "creditor_iban": EXT_IBAN, "creditor_name": "X",
         "amount_minor": 1000}, {**LILY, "Idempotency-Key": "ext-ops"})
    tid = json.loads(body)["transfer_id"]
    for outcome in ("settled", "returned"):
        status, _, body = call(
            app, "POST", f"/api/v1/transfers/{tid}/simulate-settlement",
            {"outcome": outcome}, LILY)
        assert status == 403, outcome
    assert svc.transfer(tid)["state"] == "queued"
    with pytest.raises(BankError) as exc:
        svc.simulate_external(tid, "settled", ("customer", 1), "c")
    assert exc.value.status == 403
    # Internal reversal likewise.
    status, _, body = call(
        app, "POST", "/api/v1/transfers/internal",
        {"debtor_account_id": mine[0]["account_id"],
         "creditor_account_id": mine[1]["account_id"],
         "amount_minor": 700}, {**LILY, "Idempotency-Key": "rev-ops"})
    tid2 = json.loads(body)["transfer_id"]
    status, _, _ = call(app, "POST", f"/api/v1/transfers/{tid2}/reverse",
                        {}, LILY)
    assert status == 403
    with pytest.raises(BankError):
        svc.reverse_transfer(tid2, ("customer", 1), "c")
    assert svc.balance(mine[0]["account_id"]) == 250000 - 1050 - 700
    # Ops can still do both.
    status, _, _ = call(
        app, "POST", f"/api/v1/transfers/{tid}/simulate-settlement",
        {"outcome": "settled"}, OPS)
    assert status == 200
    status, _, _ = call(app, "POST", f"/api/v1/transfers/{tid2}/reverse",
                        {}, OPS)
    assert status == 201
    assert svc.trial_balance() == 0


# ---- claims 5+6: atomicity and the overspend race --------------------

def test_transfer_rolls_back_on_mid_operation_failure(app, svc,
                                                       monkeypatch):
    mine = lily_accounts(app)
    real_audit = svc.audit

    def boom(*a, **k):
        raise RuntimeError("simulated failure after posting")

    monkeypatch.setattr(svc, "audit", boom)
    with pytest.raises(RuntimeError):
        svc.internal_transfer(mine[0]["account_id"], mine[1]["account_id"],
                              5000, "x", ("customer", 1), "atomic-1", "c")
    with pytest.raises(RuntimeError):
        svc.external_transfer(mine[0]["account_id"], EXT_IBAN, "X", 5000,
                              "x", ("customer", 1), "atomic-2", "c")
    monkeypatch.setattr(svc, "audit", real_audit)
    # Ledger exactly as seeded: no postings, transfers or idem rows.
    assert svc.balance(mine[0]["account_id"]) == 250000
    assert svc.balance(mine[1]["account_id"]) == 1000000
    assert svc.trial_balance() == 0
    assert svc.repo.one("SELECT COUNT(*) n FROM transfer")["n"] == 0
    assert svc.repo.one("SELECT COUNT(*) n FROM idempotency_key")["n"] == 0
    # The same idempotency keys are reusable after the rollback.
    t, replay = svc.internal_transfer(mine[0]["account_id"],
                                      mine[1]["account_id"], 5000, "x",
                                      ("customer", 1), "atomic-1", "c")
    assert not replay and svc.balance(mine[0]["account_id"]) == 245000


def test_concurrent_transfers_cannot_overspend(app, svc):
    mine = lily_accounts(app)
    barrier = threading.Barrier(10)

    def attempt(i):
        barrier.wait(timeout=10)
        try:
            svc.internal_transfer(mine[0]["account_id"],
                                  mine[1]["account_id"], 50000, "race",
                                  ("customer", 1), f"race-{i}", "c")
            return "ok"
        except BankError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(attempt, range(10)))
    # EUR 2,500 available, EUR 500 each: exactly five can succeed.
    assert results.count("ok") == 5
    assert results.count("INSUFFICIENT_FUNDS") == 5
    assert svc.balance(mine[0]["account_id"]) == 0  # never below floor
    assert svc.trial_balance() == 0


def test_concurrent_same_idempotency_key_posts_once(app, svc):
    mine = lily_accounts(app)
    barrier = threading.Barrier(8)

    def attempt(_):
        barrier.wait(timeout=10)
        t, replay = svc.internal_transfer(
            mine[0]["account_id"], mine[1]["account_id"], 1000, "same",
            ("customer", 1), "one-key", "c")
        return t["transfer_id"], replay

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(attempt, range(8)))
    assert len({tid for tid, _ in results}) == 1
    assert [r for _, r in results].count(False) == 1
    assert svc.balance(mine[0]["account_id"]) == 249000


# ---- claim 7: requirements.txt is real lines -------------------------

def test_requirements_txt_parses_line_by_line():
    path = Path(__file__).resolve().parent.parent / "requirements.txt"
    text = path.read_text(encoding="utf-8")
    assert "\\n" not in text  # no literal backslash-n
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    assert lines, "requirements.txt is empty"
    for line in lines:
        assert re.fullmatch(r"[A-Za-z0-9_.-]+(>=|==|~=|<=|>|<)[^,\s]+",
                            line), line
    assert {ln.split(">=")[0] for ln in lines} >= {
        "bottle", "jinja2", "gunicorn"}


# ---- claim 9: demo reset requires ops --------------------------------

def test_demo_reset_requires_ops_login(app, svc):
    mine = lily_accounts(app)
    svc.internal_transfer(mine[0]["account_id"], mine[1]["account_id"],
                          1000, "mark", ("customer", 1), "mark-1", "c")
    # API: anonymous 401, customer 403, data untouched either way.
    status, _, _ = call(app, "POST", "/api/v1/demo/reset", {})
    assert status == 401
    status, _, _ = call(app, "POST", "/api/v1/demo/reset", {}, LILY)
    assert status == 403
    assert svc.balance(mine[0]["account_id"]) == 249000
    # UI: anonymous/customer are sent to ops sign-on, nothing reset.
    for headers in (None, LILY):
        status, hdrs, _ = call(app, "POST", "/demo/reset",
                               headers=headers, form={})
        assert status in (302, 303)
        assert "/login/ops" in hdrs.get("location", "")
        assert svc.balance(mine[0]["account_id"]) == 249000
    # Ops can reset, and the seed is restored.
    status, _, _ = call(app, "POST", "/api/v1/demo/reset", {}, OPS)
    assert status == 200
    assert svc.balance(mine[0]["account_id"]) == 250000


# ---- claim 11b: frequencyPerDay is enforced --------------------------

def _ob_token(app):
    status, _, body = call(
        app, "POST", "/api/v1/open-banking/oauth2/token",
        {"grant_type": "client_credentials", "client_id": "tpp-full-demo",
         "client_secret": "full-demo-secret"})
    assert status == 200
    return {"Authorization": "Bearer " + json.loads(body)["access_token"]}


def _valid_consent(app, auth, frequency):
    status, _, body = call(
        app, "POST", "/api/v1/open-banking/consents",
        {"access": {"allAccounts": "allAccounts"},
         "recurringIndicator": True, "frequencyPerDay": frequency}, auth)
    assert status == 201, body
    cid = json.loads(body)["consentId"]
    status, _, _ = call(
        app, "POST",
        f"/api/v1/open-banking/consents/{cid}/authorisations",
        {"decision": "approve"}, auth)
    assert status == 200
    return cid


def test_frequency_per_day_enforced_and_new_consent_allowed(app):
    auth = _ob_token(app)
    cid = _valid_consent(app, auth, 2)
    for _ in range(2):
        status, _, _ = call(app, "GET", "/api/v1/open-banking/accounts",
                            headers={**auth, "Consent-ID": cid})
        assert status == 200
    status, _, body = call(app, "GET", "/api/v1/open-banking/accounts",
                           headers={**auth, "Consent-ID": cid})
    assert status == 429
    payload = json.loads(body)
    assert payload["tppMessages"][0]["code"] == "ACCESS_EXCEEDED"
    # A fresh consent has its own daily allowance.
    cid2 = _valid_consent(app, auth, 2)
    status, _, _ = call(app, "GET", "/api/v1/open-banking/accounts",
                        headers={**auth, "Consent-ID": cid2})
    assert status == 200


def test_frequency_per_day_resets_next_calendar_day(app):
    auth = _ob_token(app)
    now = [datetime(2026, 12, 28, 23, 59, tzinfo=timezone.utc)]
    app.ob._clock = lambda: now[0]  # injected clock (see open_banking)
    cid = _valid_consent(app, auth, 1)
    status, _, _ = call(app, "GET", "/api/v1/open-banking/accounts",
                        headers={**auth, "Consent-ID": cid})
    assert status == 200
    status, _, _ = call(app, "GET", "/api/v1/open-banking/accounts",
                        headers={**auth, "Consent-ID": cid})
    assert status == 429
    now[0] += timedelta(days=1)
    status, _, _ = call(app, "GET", "/api/v1/open-banking/accounts",
                        headers={**auth, "Consent-ID": cid})
    assert status == 200


def test_frequency_per_day_must_be_sane_integer(app):
    auth = _ob_token(app)
    for bad in (0, -1, 2.5, "4", True, 101):
        status, _, body = call(
            app, "POST", "/api/v1/open-banking/consents",
            {"access": {"allAccounts": "allAccounts"},
             "frequencyPerDay": bad}, auth)
        assert status == 400, bad
        assert json.loads(body)["tppMessages"][0]["code"] == "FORMAT_ERROR"


# ---- claim 12: Decimal money, no floats ------------------------------

@pytest.mark.parametrize("text,minor", [
    ("10.5", 1050), ("0.01", 1), ("125.00", 12500), ("7", 700),
    (" 3.20 ", 320), (".50", 50),
])
def test_parse_money_minor_exact(text, minor):
    assert parse_money_minor(text) == minor


@pytest.mark.parametrize("text", [
    "10.005", "abc", "-5", "0", "0.00", "1,000.00", "1e2", "NaN",
    "Infinity", "", None, "1_000", "12.34.56",
])
def test_parse_money_minor_rejects(text):
    with pytest.raises(BankError) as exc:
        parse_money_minor(text)
    assert exc.value.status == 400


def test_web_and_api_reject_float_money(app, svc):
    mine = lily_accounts(app)
    for bad_amount in ("10.005", "abc", "-1.00"):
        status, _, _ = call(
            app, "POST", "/transfer", headers=LILY,
            form={"kind": "internal", "debtor": mine[0]["account_id"],
                  "creditor": mine[1]["account_id"], "amount": bad_amount,
                  "idem": f"bad-{bad_amount}"})
        assert status == 200  # error re-render, never a 500
    assert svc.balance(mine[0]["account_id"]) == 250000
    # API: float amount_minor refused, decimal string accepted exactly.
    status, _, body = call(
        app, "POST", "/api/v1/transfers/internal",
        {"debtor_account_id": mine[0]["account_id"],
         "creditor_account_id": mine[1]["account_id"],
         "amount_minor": 10.5}, {**LILY, "Idempotency-Key": "float-1"})
    assert status == 400
    status, _, body = call(
        app, "POST", "/api/v1/transfers/internal",
        {"debtor_account_id": mine[0]["account_id"],
         "creditor_account_id": mine[1]["account_id"], "amount": "12.34"},
        {**LILY, "Idempotency-Key": "str-1"})
    assert status == 201
    assert svc.balance(mine[0]["account_id"]) == 250000 - 1234
    # Service layer refuses floats outright.
    with pytest.raises(BankError):
        svc.internal_transfer(mine[0]["account_id"], mine[1]["account_id"],
                              10.5, "x", ("customer", 1), "float-2", "c")


# ---- 502 hardening: domain errors are 4xx, surprises are JSON 500 ----

def test_malformed_payment_requests_are_4xx_not_crashes(app, svc):
    mine = lily_accounts(app)
    cases = [
        # missing debtor
        ({"creditor_account_id": mine[1]["account_id"],
          "amount_minor": 100}, "/api/v1/transfers/internal"),
        # non-integer ids / amounts
        ({"debtor_account_id": "x", "creditor_account_id": 2,
          "amount_minor": 100}, "/api/v1/transfers/internal"),
        ({"debtor_account_id": mine[0]["account_id"],
          "creditor_account_id": mine[1]["account_id"],
          "amount_minor": "abc"}, "/api/v1/transfers/internal"),
        # dashed IBAN used to raise ValueError inside valid_iban
        ({"debtor_account_id": mine[0]["account_id"],
          "creditor_iban": "DE89-3704-0044-0532-0130-00",
          "creditor_name": "X", "amount_minor": 100},
         "/api/v1/transfers/external"),
        # missing creditor IBAN
        ({"debtor_account_id": mine[0]["account_id"],
          "creditor_name": "X", "amount_minor": 100},
         "/api/v1/transfers/external"),
    ]
    for i, (payload, path) in enumerate(cases):
        status, _, body = call(app, "POST", path, payload,
                               {**LILY, "Idempotency-Key": f"bad-{i}"})
        assert 400 <= status < 500, (payload, status, body)
        assert "error" in json.loads(body)
    # Non-object JSON body.
    status, _, body = call(app, "POST", "/api/v1/transfers/internal",
                           ["not", "an", "object"],
                           {**LILY, "Idempotency-Key": "bad-body"})
    assert status == 400 and "error" in json.loads(body)
    assert svc.trial_balance() == 0
    assert svc.balance(mine[0]["account_id"]) == 250000


def test_unexpected_error_is_logged_500_json(app, svc, monkeypatch):
    mine = lily_accounts(app)

    def boom(*a, **k):
        raise RuntimeError("simulated unexpected failure")

    monkeypatch.setattr(svc, "internal_transfer", boom)
    status, hdrs, body = call(
        app, "POST", "/api/v1/transfers/internal",
        {"debtor_account_id": mine[0]["account_id"],
         "creditor_account_id": mine[1]["account_id"], "amount_minor": 100},
        {**LILY, "Idempotency-Key": "boom-1",
         "X-Correlation-ID": "corr-boom"})
    assert status == 500
    payload = json.loads(body)
    assert payload["error"]["code"] == "INTERNAL_ERROR"
    assert payload["error"]["correlation_id"] == "corr-boom"
    assert "simulated" not in body.decode()  # no internals leaked


# ---- reviewer reproductions, exact scenarios -------------------------

def test_reviewer_million_euro_self_overdraft_blocked(app, svc):
    # Reviewer: customer self-granted a EUR 1,000,000 overdraft and
    # spent EUR 5,000 of it. Both steps must now be impossible.
    status, _, body = call(
        app, "POST", "/api/v1/accounts",
        {"customer_id": 1, "account_type": "current",
         "overdraft_limit_minor": 100_000_000}, LILY)
    assert status in (400, 403)
    with pytest.raises(BankError):
        svc.open_account(1, "current", ("customer", 1), "c",
                         overdraft_limit_minor=100_000_000)
    # Even ops cannot grant EUR 1,000,000: cap is EUR 5,000.
    with pytest.raises(BankError) as exc:
        svc.open_account(1, "current", ("ops", "t"), "c",
                         overdraft_limit_minor=100_000_000)
    assert exc.value.status == 400
    # And a fresh own account has no overdraft to spend against.
    acct = svc.open_account(1, "current", ("customer", 1), "c")
    assert acct["overdraft_limit_minor"] == 0
    mine = lily_accounts(app)
    with pytest.raises(BankError) as exc:
        svc.internal_transfer(acct["account_id"], mine[0]["account_id"],
                              500_000, "spend", ("customer", 1),
                              "million-spend", "c")
    assert exc.value.code == "INSUFFICIENT_FUNDS"


def test_reviewer_web_form_cannot_move_1000_from_another_customer(app, svc):
    other = verified_customer(svc, "Victim Person")
    theirs = svc.open_account(other["customer_id"], "current",
                              ("ops", "t"), "c")
    mine = lily_accounts(app)
    svc.internal_transfer(mine[1]["account_id"], theirs["account_id"],
                          150_000, "fund", ("ops", "t"), "victim-fund", "c")
    # The API blocked this; the web form used to allow it.
    status, _, body = call(
        app, "POST", "/transfer", headers=LILY,
        form={"kind": "internal", "debtor": theirs["account_id"],
              "creditor": mine[0]["account_id"], "amount": "1000.00",
              "idem": "web-1000"})
    assert status == 200 and b"not found" in body.lower()
    assert svc.balance(theirs["account_id"]) == 150_000
    assert svc.balance(mine[0]["account_id"]) == 250_000
    assert svc.trial_balance() == 0


def test_crash_between_postings_leaves_ledger_balanced(app, svc,
                                                       monkeypatch):
    # Reviewer: simulated crash mid-transfer left the ledger EUR 100
    # unbalanced with no transfer recorded. Fail on the second
    # posting insert, i.e. genuinely between postings.
    mine = lily_accounts(app)
    real_execute = svc.repo.execute
    state = {"postings": 0}

    def flaky(sql, args=()):
        if sql.startswith("INSERT INTO posting"):
            state["postings"] += 1
            if state["postings"] == 2:
                raise RuntimeError("simulated crash between postings")
        return real_execute(sql, args)

    monkeypatch.setattr(svc.repo, "execute", flaky)
    with pytest.raises(RuntimeError):
        svc.internal_transfer(mine[0]["account_id"], mine[1]["account_id"],
                              10_000, "crash", ("customer", 1),
                              "crash-1", "c")
    monkeypatch.setattr(svc.repo, "execute", real_execute)
    assert svc.trial_balance() == 0
    assert svc.balance(mine[0]["account_id"]) == 250_000
    assert svc.balance(mine[1]["account_id"]) == 1_000_000
    assert svc.repo.one("SELECT COUNT(*) n FROM transfer")["n"] == 0
    assert svc.repo.one(
        "SELECT COUNT(*) n FROM journal_entry "
        "WHERE entry_type='transfer'")["n"] == 0


def test_concurrent_transfers_respect_overdraft_floor(app, svc):
    # Hammer an account with an arranged overdraft: final balance may
    # reach but never pass -overdraft_limit.
    other = verified_customer(svc, "Race Person")
    acct = svc.open_account(other["customer_id"], "current", ("ops", "t"),
                            "c", overdraft_limit_minor=50_000)
    mine = lily_accounts(app)
    svc.internal_transfer(mine[0]["account_id"], acct["account_id"],
                          50_000, "fund", ("ops", "t"), "race-fund", "c")
    # Available = 500.00 balance + 500.00 overdraft = EUR 1,000;
    # 20 x EUR 100 attempts -> exactly 10 succeed, floor -500.00.
    barrier = threading.Barrier(20)

    def attempt(i):
        barrier.wait(timeout=10)
        try:
            svc.internal_transfer(acct["account_id"],
                                  mine[0]["account_id"], 10_000, "race",
                                  ("customer", other["customer_id"]),
                                  f"od-race-{i}", "c")
            return "ok"
        except BankError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(attempt, range(20)))
    assert results.count("ok") == 10
    assert svc.balance(acct["account_id"]) == -50_000
    assert svc.balance(acct["account_id"]) >= -acct["overdraft_limit_minor"]
    assert svc.trial_balance() == 0


@pytest.mark.parametrize("bad_amount", ["1,50", "abc"])
def test_web_form_bad_amount_is_validation_message_not_500(app, svc,
                                                           bad_amount):
    # Reviewer: "1,50" and "abc" returned 500. Choice, documented in
    # README: dot-decimal only; comma input is rejected with a clear
    # validation message on the re-rendered form, never a 500.
    mine = lily_accounts(app)
    status, _, body = call(
        app, "POST", "/transfer", headers=LILY,
        form={"kind": "internal", "debtor": mine[0]["account_id"],
              "creditor": mine[1]["account_id"], "amount": bad_amount,
              "idem": f"bad-amt-{bad_amount}"})
    assert status == 200
    assert b"must be a number like 125.00" in body
    assert svc.balance(mine[0]["account_id"]) == 250_000
    assert svc.trial_balance() == 0


def test_ops_transfer_screen_lists_all_accounts(app, svc):
    # Reviewer: ops transfer screen had empty account lists (scoped
    # to ops' own accounts, of which there are none).
    mine = lily_accounts(app)
    status, _, body = call(app, "GET", "/transfer", headers=OPS)
    assert status == 200
    for acct in mine:
        assert acct["iban"].encode() in body
        assert f'value="{acct["account_id"]}"'.encode() in body
    # Customer screen still lists only their own accounts.
    other = verified_customer(svc, "Hidden Person")
    theirs = svc.open_account(other["customer_id"], "current",
                              ("ops", "t"), "c")
    status, _, body = call(app, "GET", "/transfer", headers=LILY)
    assert status == 200
    assert theirs["iban"].encode() not in body
    assert mine[0]["iban"].encode() in body

# ---- follow-up: transfer reads are ownership-checked ----------------

def test_get_transfer_debtor_creditor_ops_system_ok_unrelated_404(app, svc):
    mine = lily_accounts(app)
    other = verified_customer(svc, "Creditor Person")
    theirs = svc.open_account(other["customer_id"], "current",
                              ("ops", "t"), "c")
    unrelated = verified_customer(svc, "Unrelated Person")
    t, _ = svc.internal_transfer(mine[0]["account_id"],
                                 theirs["account_id"], 1000, "pay",
                                 ("customer", 1), "read-1", "c")
    tid = t["transfer_id"]
    # Debtor-owner and creditor-owner can read; ops/system any.
    assert svc.get_transfer(tid, ("customer", 1))["transfer_id"] == tid
    assert svc.get_transfer(
        tid, ("customer", other["customer_id"]))["transfer_id"] == tid
    assert svc.get_transfer(tid, ("ops", "t"))["transfer_id"] == tid
    assert svc.get_transfer(
        tid, ("system", "batch"))["transfer_id"] == tid
    # Unrelated customer: same 404 shape as a missing transfer, so
    # transfer IDs cannot be probed (api-spec section 1).
    with pytest.raises(BankError) as denied:
        svc.get_transfer(tid, ("customer", unrelated["customer_id"]))
    with pytest.raises(BankError) as missing:
        svc.get_transfer(999999, ("customer", 1))
    assert denied.value.status == missing.value.status == 404
    assert denied.value.code == missing.value.code == "NOT_FOUND"
    assert denied.value.message == missing.value.message
    # Anonymous is 401; a non-customer mandate role is 403.
    with pytest.raises(BankError) as exc:
        svc.get_transfer(tid, None)
    assert exc.value.status == 401
    assert exc.value.code == "UNAUTHENTICATED"
    with pytest.raises(BankError) as exc:
        svc.get_transfer(tid, ("tpp", "tpp-full-demo"))
    assert exc.value.status == 403
    # External transfer: no creditor account, debtor side only.
    ext, _ = svc.external_transfer(mine[0]["account_id"], EXT_IBAN, "X",
                                   500, "ext", ("customer", 1),
                                   "read-2", "c")
    assert svc.get_transfer(
        ext["transfer_id"], ("customer", 1))["state"] == "queued"
    with pytest.raises(BankError) as exc:
        svc.get_transfer(ext["transfer_id"],
                         ("customer", other["customer_id"]))
    assert exc.value.status == 404


def test_get_transfer_api_owner_ops_ok_anon_401(app, svc):
    # App level: demo auth only has lily/ops actors, so the
    # unrelated-customer case is pinned at the service layer above.
    mine = lily_accounts(app)
    status, _, body = call(
        app, "POST", "/api/v1/transfers/internal",
        {"debtor_account_id": mine[0]["account_id"],
         "creditor_account_id": mine[1]["account_id"],
         "amount_minor": 700}, {**LILY, "Idempotency-Key": "read-api"})
    tid = json.loads(body)["transfer_id"]
    for headers in (LILY, OPS):
        status, _, body = call(app, "GET", f"/api/v1/transfers/{tid}",
                               headers=headers)
        assert status == 200
        assert json.loads(body)["transfer_id"] == tid
    status, _, body = call(app, "GET", f"/api/v1/transfers/{tid}")
    assert status == 401
    assert json.loads(body)["error"]["code"] == "UNAUTHENTICATED"
    # Missing transfer for a logged-in owner: same 404 shape.
    status, _, body = call(app, "GET", "/api/v1/transfers/999999",
                           headers=LILY)
    assert status == 404
    assert json.loads(body)["error"]["code"] == "NOT_FOUND"


# ---- follow-up: standing-order run-due is ops/system only -----------

def test_run_due_requires_ops_or_system(app, svc):
    from datetime import date
    mine = lily_accounts(app)
    today = date.today().isoformat()  # seeded rent is due today
    # Customer denied on every surface, with no side effects.
    status, _, body = call(app, "POST",
                           "/api/v1/standing-orders/run-due",
                           {"business_date": today}, LILY)
    assert status == 403
    assert json.loads(body)["error"]["code"] == "FORBIDDEN"
    status, _, _ = call(app, "POST", "/api/v1/standing-orders/run-due",
                        {"business_date": today})
    assert status == 401  # anonymous
    status, _, body = call(
        app, "POST", "/standing-orders", headers=LILY,
        form={"action": "run-due", "business_date": today})
    assert status == 200  # form re-renders with the error
    assert b"FORBIDDEN" in body
    with pytest.raises(BankError) as exc:
        svc.run_due_standing_orders(today, ("customer", 1), "c")
    assert exc.value.status == 403
    assert exc.value.code == "FORBIDDEN"
    with pytest.raises(BankError) as exc:
        svc.run_due_standing_orders(today, None, "c")
    assert exc.value.status == 401
    # Nothing executed: rent still due, balance untouched.
    assert svc.balance(mine[0]["account_id"]) == 250000
    assert svc.standing_order_executions() == []
    # System actor (scheduler) runs the seeded rent.
    summary = svc.run_due_standing_orders(
        today, ("system", "standing-orders"), "c")
    assert summary["executed"] == 1 and summary["failed"] == 0
    assert svc.balance(mine[0]["account_id"]) == 250000 - 85050
    # Ops actor via the API runs a newly-due order.
    svc.create_standing_order(1, mine[0]["account_id"], 1000, "weekly",
                              today, ("customer", 1), "c",
                              creditor_id=mine[1]["account_id"])
    status, _, body = call(app, "POST",
                           "/api/v1/standing-orders/run-due",
                           {"business_date": today}, OPS)
    assert status == 200
    assert json.loads(body)["executed"] == 1
    assert svc.balance(mine[1]["account_id"]) == 1000000 + 1000
    assert svc.trial_balance() == 0

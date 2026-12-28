"""COBOL EOD batch (LIL-FR-31) + ops reconciliation (LIL-FR-13/27).

Engine honesty is tested, not assumed: where cobc is absent the run
must label itself a Python simulation with COBOL NOT executed; where
cobc is present the real program is compiled, run, and its postings
file must be byte-identical to the simulation's.
"""
import json
import os
import shutil
from datetime import date
from io import BytesIO

import pytest

from lilium_bank import eod_batch
from lilium_bank.app import create_app
from lilium_bank.eod_batch import (build_extract, interest_minor,
                                   is_month_end, parse_postings,
                                   run_cobol, simulate_eod)
from lilium_bank.errors import BankError
from lilium_bank.ops import ageing_bucket

LILY = {"X-Demo-Actor": "lily"}
OPS = {"X-Demo-Actor": "ops"}
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


def lily_accounts(app):
    s, b = call(app, "GET", "/api/v1/accounts", headers=LILY)
    assert s == 200
    return json.loads(b)["accounts"]


# ---- interest / fee rules -------------------------------------------------

def test_interest_maths_act365_half_up():
    # Lily's seeded savings: EUR 10,000 at 2.50% ACT/365 for one day
    assert interest_minor(1_000_000) == 68          # 68.4931... -> 68
    assert interest_minor(7_300) == 1               # exactly 0.5 -> up
    assert interest_minor(7_299) == 0               # sub-cent -> nothing
    assert interest_minor(0) == 0
    assert interest_minor(-50_000) == 0             # no debit interest
    assert is_month_end(date(2026, 12, 31))
    assert is_month_end(date(2028, 2, 29))          # leap year
    assert not is_month_end(date(2026, 12, 30))


def test_eod_month_end_interest_and_fee(app, svc):
    cur, sav = lily_accounts(app)
    s, b = call(app, "POST", "/api/v1/ops/eod-batch",
                {"business_date": "2026-12-31"}, OPS)
    run = json.loads(b)
    assert s == 201 and run["replayed"] is False
    assert run["idempotency_key"] == "eod-2026-12-31"
    assert run["month_end"] is True
    assert run["interest_total_minor"] == 68
    assert run["fee_total_minor"] == 250
    assert run["fee_skipped_count"] == 0
    assert run["postings_imported"] == 2
    assert run["trial_balance_minor"] == 0 and svc.trial_balance() == 0
    assert svc.balance(cur["account_id"]) == 250_000 - 250
    assert svc.balance(sav["account_id"]) == 1_000_000 + 68
    # Contra accounts carry the other leg, visibly.
    assert svc.balance(svc.internal_account(
        "INT-INTEREST-EXPENSE")["account_id"]) == -68
    assert svc.balance(svc.internal_account(
        "INT-FEE-INCOME")["account_id"]) == 250
    # Engine honesty: label must match reality on this machine.
    cobc_here = bool(shutil.which("cobc")
                     and eod_batch.cobol_source_path())
    assert run["cobol_executed"] is cobc_here
    if cobc_here:
        assert run["engine"] == "cobol-gnucobol"
        assert "ENGINE: GNUCOBOL" in run["report_text"]
    else:
        assert run["engine"] == "python-simulation"
        assert "NOT executed" in run["engine_label"]
        assert "COBOL NOT EXECUTED" in run["report_text"]
    assert "TRIAL BALANCE CHECK" in run["report_text"]


def test_eod_non_month_end_interest_only(app, svc):
    cur, sav = lily_accounts(app)
    s, b = call(app, "POST", "/api/v1/ops/eod-batch",
                {"business_date": "2026-12-30"}, OPS)
    run = json.loads(b)
    assert s == 201 and run["month_end"] is False
    assert run["interest_total_minor"] == 68
    assert run["fee_total_minor"] == 0 and run["fee_posting_count"] == 0
    assert svc.balance(cur["account_id"]) == 250_000


def test_eod_idempotent_per_business_date(app, svc):
    cur, sav = lily_accounts(app)
    s1, b1 = call(app, "POST", "/api/v1/ops/eod-batch",
                  {"business_date": "2026-12-31"}, OPS)
    balances = (svc.balance(cur["account_id"]),
                svc.balance(sav["account_id"]))
    s2, b2 = call(app, "POST", "/api/v1/ops/eod-batch",
                  {"business_date": "2026-12-31"}, OPS)
    run1, run2 = json.loads(b1), json.loads(b2)
    assert (s1, s2) == (201, 200)
    assert run2["replayed"] is True
    assert run2["batch_run_id"] == run1["batch_run_id"]
    assert (svc.balance(cur["account_id"]),
            svc.balance(sav["account_id"])) == balances
    assert svc.trial_balance() == 0


def _funded_customer(svc, amount_minor, account_type="current"):
    c = svc.create_customer("Batch Tester", "bt@example.invalid",
                            ("ops", "t"), "c")
    svc.kyc_decision(c["customer_id"], "verified", ("ops", "t"), "c")
    acct = svc.open_account(c["customer_id"], account_type,
                            ("ops", "t"), "c")
    lily_current = svc.accounts_for(1)[0]
    svc.internal_transfer(lily_current["account_id"],
                          acct["account_id"], amount_minor, "fund",
                          ("ops", "t"), f"fund-{acct['account_id']}", "c")
    return acct


def test_eod_fee_skipped_insufficient_funds(app, svc):
    poor = _funded_customer(svc, 100)               # EUR 1.00 < EUR 2.50
    run = svc.run_eod_batch("2026-12-31", ("ops", "t"), "c")
    skipped = [e for e in run["exceptions"]
               if e["account_id"] == poor["account_id"]]
    assert len(skipped) == 1
    assert skipped[0]["reason_code"] == "AM04"
    assert skipped[0]["amount_minor"] == 250        # attempted, not taken
    assert svc.balance(poor["account_id"]) == 100   # no partial fee
    assert run["fee_total_minor"] == 250            # Lily's fee only
    assert svc.trial_balance() == 0


def test_eod_fee_skipped_frozen_but_savings_interest_credits(app, svc):
    cur, sav = lily_accounts(app)
    svc.repo.execute("UPDATE account SET status='frozen' "
                     "WHERE account_id IN (?,?)",
                     (cur["account_id"], sav["account_id"]))
    run = svc.run_eod_batch("2026-12-31", ("ops", "t"), "c")
    assert [e["reason_code"] for e in run["exceptions"]] == ["FROZEN"]
    assert svc.balance(cur["account_id"]) == 250_000
    # Frozen accepts inbound credits (LIL-FR-06), interest included.
    assert svc.balance(sav["account_id"]) == 1_000_068


# ---- file contract ----------------------------------------------------------

def _sample_extract():
    accounts = [
        {"account_id": 6, "account_number": "0000001001",
         "account_type": "current", "status": "open",
         "balance_minor": 250_000, "overdraft_limit_minor": 0},
        {"account_id": 7, "account_number": "0000001002",
         "account_type": "savings", "status": "open",
         "balance_minor": 1_000_000, "overdraft_limit_minor": 0},
        {"account_id": 8, "account_number": "0000001003",
         "account_type": "current", "status": "open",
         "balance_minor": -500, "overdraft_limit_minor": 0},
    ]
    return build_extract(date(2026, 12, 31), accounts, 5, 3)


def test_fixed_width_contract_and_simulation_golden():
    extract = _sample_extract()
    lines = extract.splitlines()
    assert all(len(ln) == 80 for ln in lines)
    assert lines[0].startswith("H2026123100250000000250Y")
    assert lines[-1].startswith("T0000000003+000001249500")
    postings, report = simulate_eod(extract)
    assert all(len(ln) == 80 for ln in postings.splitlines())
    items, exceptions, totals = parse_postings(postings, date(2026, 12, 31))
    assert totals == {"interest_total_minor": 68, "fee_total_minor": 250,
                      "fee_skipped_count": 1}       # acct 8: AM04
    assert exceptions[0]["reason_code"] == "AM04"
    assert {i["kind"] for i in items} == {"interest", "fee"}
    assert "INPUT TRAILER CHECK: OK" in report


def test_extract_trailer_mismatch_refused():
    extract = _sample_extract().replace("T0000000003", "T0000000009")
    with pytest.raises(BankError) as exc:
        simulate_eod(extract)
    assert exc.value.code == "BATCH_INPUT_INVALID"


def test_postings_trailer_tamper_refused():
    postings, _ = simulate_eod(_sample_extract())
    tampered = postings.replace("000000000068", "000000000069", 1)
    with pytest.raises(BankError) as exc:
        parse_postings(tampered, date(2026, 12, 31))
    assert exc.value.code == "BATCH_OUTPUT_INVALID"


def test_cobol_source_structure():
    path = os.path.join(REPO, "cobol", "lileod01.cbl")
    source = open(path, encoding="utf-8").read()
    for token in (">>SOURCE FREE", "IDENTIFICATION DIVISION",
                  "PROGRAM-ID. LILEOD01", "ENVIRONMENT DIVISION",
                  "FILE-CONTROL", "SELECT EOD-INPUT",
                  "SELECT EOD-POSTINGS", "SELECT EOD-REPORT",
                  "DATA DIVISION", "FILE SECTION", "FD EOD-INPUT",
                  "FD EOD-POSTINGS", "FD EOD-REPORT",
                  "WORKING-STORAGE SECTION", "PROCEDURE DIVISION",
                  "INTEREST-PARA", "FEE-PARA", "CHECK-TRAILER-PARA",
                  "WRITE-REPORT-SUMMARY-PARA", "STOP RUN RETURNING",
                  "PIC X(80)"):
        assert token in source, token
    # Record layouts in the source sum to the 80-byte contract.
    assert "PIC X(36)" in source and "PIC X(26)" in source


@pytest.mark.skipif(not shutil.which("cobc"),
                    reason="cobc (GnuCOBOL) not installed here; "
                           "simulation path is labelled instead")
def test_cobol_compiles_runs_and_matches_simulation():
    extract = _sample_extract()
    cobol_postings, cobol_report = run_cobol(extract)
    sim_postings, _ = simulate_eod(extract)
    assert cobol_postings == sim_postings           # byte-identical
    assert "ENGINE: GNUCOBOL" in cobol_report
    assert "INPUT TRAILER CHECK: OK" in cobol_report


def test_forced_cobol_without_compiler_errors_not_simulates(monkeypatch):
    monkeypatch.setenv("LILIUM_EOD_ENGINE", "cobol")
    monkeypatch.setattr(eod_batch.shutil, "which", lambda _: None)
    with pytest.raises(BankError) as exc:
        eod_batch.run_engine(_sample_extract())
    assert exc.value.code == "BATCH_ENGINE_UNAVAILABLE"


def test_forced_simulation_is_labelled(monkeypatch):
    monkeypatch.setenv("LILIUM_EOD_ENGINE", "simulate")
    _, report, engine = eod_batch.run_engine(_sample_extract())
    assert engine == "python-simulation"
    assert "COBOL NOT EXECUTED" in report


# ---- reconciliation / ops (LIL-FR-13/27) -----------------------------------

def test_ageing_bucket_boundaries():
    assert [ageing_bucket(d) for d in (0, 1, 2, 3, 4, 7, 8, 30, 31, 90)] \
        == ["0-1", "0-1", "2-3", "2-3", "4-7", "4-7",
            "8-30", "8-30", "31+", "31+"]


def test_reconciliation_healthy_on_seed(app, svc):
    report = svc.reconciliation_report("2026-12-28")
    assert report["healthy"] is True
    assert report["trial_balance"]["net_minor"] == 0
    assert report["trial_balance"]["balanced"] is True
    assert report["trial_balance"]["total_credits_minor"] == \
        report["trial_balance"]["total_debits_minor"]
    assert report["suspense"]["matches_queued"] is True
    assert report["settlement"]["matches_settled"] is True
    assert report["exceptions"] == []
    assert report["last_eod_batch"] is None


def test_reconciliation_queued_ageing_and_stale_exception(app, svc):
    cur, _ = lily_accounts(app)
    s, b = call(app, "POST", "/api/v1/transfers/external",
                {"debtor_account_id": cur["account_id"],
                 "creditor_iban": "DE89370400440532013000",
                 "creditor_name": "Example", "amount_minor": 10_000},
                {**LILY, "Idempotency-Key": "ageing-1"})
    tid = json.loads(b)["transfer_id"]
    svc.repo.execute("UPDATE transfer SET created_at=? "
                     "WHERE transfer_id=?",
                     ("2027-01-10T09:00:00+00:00", tid))
    report = svc.reconciliation_report("2027-01-20")   # 10 days old
    buckets = {b["bucket"]: b
               for b in report["queued_external_ageing"]["buckets"]}
    assert buckets["8-30"] == {"bucket": "8-30", "count": 1,
                               "total_minor": 10_000}
    item = report["queued_external_ageing"]["items"][0]
    assert item["age_days"] == 10 and item["ageing_bucket"] == "8-30"
    assert report["suspense"]["balance_minor"] == 10_000
    assert report["suspense"]["matches_queued"] is True
    assert [e["type"] for e in report["exceptions"]] == \
        ["stale_queued_external"]
    assert report["healthy"] is False


def test_reconciliation_detects_unbalanced_entry(app, svc):
    cur, _ = lily_accounts(app)
    # Inject corruption directly, bypassing the service layer.
    cur_id = svc.repo.execute(
        "INSERT INTO journal_entry(entry_type,value_date,"
        "booking_timestamp,correlation_id,narrative) "
        "VALUES('corrupt','2026-12-28','2026-12-28T00:00:00+00:00',"
        "'test','injected unbalanced entry')").lastrowid
    svc.repo.execute(
        "INSERT INTO posting(entry_id,account_id,amount_minor,currency,"
        "sequence_no) VALUES(?,?,777,'EUR',1)",
        (cur_id, cur["account_id"]))
    report = svc.reconciliation_report("2026-12-28")
    assert report["trial_balance"]["net_minor"] == 777
    assert report["trial_balance"]["balanced"] is False
    assert report["trial_balance"]["unbalanced_journal_entries"] == [
        {"entry_id": cur_id, "total_minor": 777, "posting_count": 1}]
    assert "unbalanced_journal_entry" in \
        [e["type"] for e in report["exceptions"]]
    assert report["healthy"] is False


def test_ops_api_auth_and_shapes(app, svc):
    for path in ("/api/v1/reports/reconciliation",
                 "/api/v1/reports/trial-balance",
                 "/api/v1/ops/eod-batch/latest"):
        assert call(app, "GET", path)[0] == 401
        assert call(app, "GET", path, headers=LILY)[0] == 403
        assert call(app, "GET", path, headers=OPS)[0] == 200
    assert call(app, "POST", "/api/v1/ops/eod-batch",
                {"business_date": "2026-12-31"}, LILY)[0] == 403
    s, b = call(app, "GET", "/api/v1/ops/eod-batch/latest", headers=OPS)
    assert json.loads(b) == {"batch_run": None}
    s, b = call(app, "GET", "/api/v1/ops/eod-batch/2026-12-31",
                headers=OPS)
    assert s == 404
    call(app, "POST", "/api/v1/ops/eod-batch",
         {"business_date": "2026-12-31"}, OPS)
    s, b = call(app, "GET", "/api/v1/ops/eod-batch/latest", headers=OPS)
    latest = json.loads(b)["batch_run"]
    assert latest["business_date"] == "2026-12-31"
    assert latest["report_text"] and latest["input_extract"]
    s, b = call(app, "GET",
                "/api/v1/reports/reconciliation?as_of=2027-01-01",
                headers=OPS)
    report = json.loads(b)
    assert report["screen"] == "SCR-OPS-01"
    assert report["last_eod_batch"]["business_date"] == "2026-12-31"
    assert report["trial_balance"]["balanced"] is True


def test_ops_page_renders_scr_ops_01(app, svc):
    svc.run_eod_batch("2026-12-31", ("ops", "t"), "c")
    s, b = call(app, "GET", "/ops", headers={"Cookie": "lilium_actor=ops"})
    html = b.decode()
    assert s == 200 and "SCR-OPS-01" in html
    assert "Reconciliation" in html and "LILEOD01" in html
    assert "INT-SUSPENSE" in html


def test_demo_reset_clears_batch_runs(app, svc):
    svc.run_eod_batch("2026-12-31", ("ops", "t"), "c")
    s, _ = call(app, "POST", "/api/v1/demo/reset", {}, OPS)
    assert s == 200 and svc.eod_batch_latest() is None
    run = svc.run_eod_batch("2026-12-31", ("ops", "t"), "c")
    assert run["replayed"] is False
    assert svc.trial_balance() == 0

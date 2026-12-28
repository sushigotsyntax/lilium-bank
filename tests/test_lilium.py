
import json, pytest
from lilium_bank.app import create_app
from lilium_bank.iban import valid_iban, make_de_iban
from bottle import request
# Use service + WSGI test via webtest-free helper: call app with environ
from io import BytesIO
def call(app,method,path,body=None,headers=None):
    data=json.dumps(body).encode() if body is not None else b""
    env={"REQUEST_METHOD":method,"PATH_INFO":path,"SCRIPT_NAME":"","SERVER_NAME":"t","SERVER_PORT":"80","wsgi.input":BytesIO(data),"wsgi.errors":__import__("sys").stderr,"CONTENT_LENGTH":str(len(data)),"CONTENT_TYPE":"application/json"}
    for k,v in (headers or {}).items(): env["HTTP_"+k.upper().replace("-","_")]=v
    status={}
    out=b"".join(app.wsgi(env,lambda s,h,e=None:status.update(s=s)))
    return int(status["s"].split()[0]),out
@pytest.fixture()
def app(): return create_app()
@pytest.fixture()
def svc(app): return app.svc
LILY={"X-Demo-Actor":"lily"};OPS={"X-Demo-Actor":"ops"}
def accounts(app):
    s,b=call(app,"GET","/api/v1/accounts",headers=LILY);assert s==200;return json.loads(b)["accounts"]
def test_seed_trial_balance_zero_and_lily(svc):
    assert svc.trial_balance()==0
    assert svc.customer(1)["legal_name"]=="Lily Luu"
def test_iban_generation_and_validation():
    assert valid_iban(make_de_iban("0000001001"))
    assert valid_iban("DE89370400440532013000")
    assert not valid_iban("DE89370400440532013001")
def test_internal_transfer_balanced(app,svc):
    a=accounts(app);cur,sav=a[0],a[1]
    s,b=call(app,"POST","/api/v1/transfers/internal",{"debtor_account_id":cur["account_id"],"creditor_account_id":sav["account_id"],"amount_minor":1000,"remittance_information":"test"},{**LILY,"Idempotency-Key":"k1"})
    assert s==201 and json.loads(b)["state"]=="settled"
    assert svc.balance(cur["account_id"])==249000 and svc.trial_balance()==0
def test_idempotency_replay_and_conflict(app):
    a=accounts(app);body={"debtor_account_id":a[0]["account_id"],"creditor_account_id":a[1]["account_id"],"amount_minor":500}
    s1,b1=call(app,"POST","/api/v1/transfers/internal",body,{**LILY,"Idempotency-Key":"same"})
    s2,b2=call(app,"POST","/api/v1/transfers/internal",body,{**LILY,"Idempotency-Key":"same"})
    assert (s1,s2)==(201,200) and json.loads(b1)["transfer_id"]==json.loads(b2)["transfer_id"]
    body2=dict(body,amount_minor=600)
    s3,b3=call(app,"POST","/api/v1/transfers/internal",body2,{**LILY,"Idempotency-Key":"same"})
    assert s3==409 and json.loads(b3)["error"]["code"]=="IDEMPOTENCY_CONFLICT"
def test_insufficient_funds_am04(app):
    a=accounts(app)
    s,b=call(app,"POST","/api/v1/transfers/internal",{"debtor_account_id":a[0]["account_id"],"creditor_account_id":a[1]["account_id"],"amount_minor":999999}, {**LILY,"Idempotency-Key":"big"})
    assert s==422 and json.loads(b)["error"]["reason_code"]=="AM04"
def test_external_fee_and_settlement(app,svc):
    a=accounts(app)
    s,b=call(app,"POST","/api/v1/transfers/external",{"debtor_account_id":a[0]["account_id"],"creditor_iban":"DE89370400440532013000","creditor_name":"Example","amount_minor":10000},{**LILY,"Idempotency-Key":"ext1"})
    t=json.loads(b);assert s==201 and t["state"]=="queued" and t["fee_minor"]==50
    assert svc.balance(a[0]["account_id"])==250000-10050
    s,b=call(app,"POST",f"/api/v1/transfers/{t['transfer_id']}/simulate-settlement",{"outcome":"settled"},OPS)
    assert json.loads(b)["state"]=="settled" and svc.trial_balance()==0
def test_external_return_reason_and_fee_retained(app,svc):
    a=accounts(app)
    s,b=call(app,"POST","/api/v1/transfers/external",{"debtor_account_id":a[0]["account_id"],"creditor_iban":"DE89370400440532013000","creditor_name":"Example","amount_minor":2000},{**LILY,"Idempotency-Key":"ext2"})
    tid=json.loads(b)["transfer_id"]
    s,b=call(app,"POST",f"/api/v1/transfers/{tid}/simulate-settlement",{"outcome":"returned","reason_code":"AC04"},OPS)
    t=json.loads(b);assert t["state"]=="returned" and t["reason_code"]=="AC04"
    assert svc.balance(a[0]["account_id"])==250000-50 and svc.trial_balance()==0
def test_invalid_iban_rejected(app):
    a=accounts(app)
    s,b=call(app,"POST","/api/v1/transfers/external",{"debtor_account_id":a[0]["account_id"],"creditor_iban":"DE00INVALID","creditor_name":"X","amount_minor":100},{**LILY,"Idempotency-Key":"bad"})
    assert s==422 and json.loads(b)["error"]["code"]=="INVALID_IBAN"
def test_reversal_restores_balance(app,svc):
    a=accounts(app)
    s,b=call(app,"POST","/api/v1/transfers/internal",{"debtor_account_id":a[0]["account_id"],"creditor_account_id":a[1]["account_id"],"amount_minor":700},{**LILY,"Idempotency-Key":"rev"})
    tid=json.loads(b)["transfer_id"]
    s,b=call(app,"POST",f"/api/v1/transfers/{tid}/reverse",{},OPS)
    assert s==201 and svc.balance(a[0]["account_id"])==250000 and svc.trial_balance()==0
def test_kyc_gate_and_health(app):
    s,b=call(app,"GET","/api/v1/health");assert s==200 and json.loads(b)["adapter"]=="sqlite-demo"
    s,b=call(app,"POST","/api/v1/customers",{"legal_name":"New Person","email":"n@example.invalid"},OPS)
    cid=json.loads(b)["customer_id"]
    s,b=call(app,"POST","/api/v1/accounts",{"customer_id":cid,"account_type":"current"},OPS)
    assert s==422 and json.loads(b)["error"]["code"]=="KYC_NOT_VERIFIED"
    call(app,"POST",f"/api/v1/customers/{cid}/kyc-decisions",{"decision":"verified"},OPS)
    s,b=call(app,"POST","/api/v1/accounts",{"customer_id":cid,"account_type":"current"},OPS)
    assert s==201 and valid_iban(json.loads(b)["iban"])
def test_missing_idempotency_key(app):
    a=accounts(app)
    s,b=call(app,"POST","/api/v1/transfers/internal",{"debtor_account_id":a[0]["account_id"],"creditor_account_id":a[1]["account_id"],"amount_minor":100},LILY)
    assert s==400
def test_audit_written(app,svc):
    a=accounts(app)
    call(app,"POST","/api/v1/transfers/internal",{"debtor_account_id":a[0]["account_id"],"creditor_account_id":a[1]["account_id"],"amount_minor":100},{**LILY,"Idempotency-Key":"aud"})
    assert svc.repo.one("SELECT COUNT(*) n FROM audit_log WHERE action='transfer.internal.settled'")["n"]==1

# ---- slice 2: statements (LIL-FR-25/26) ----
import os, sys
from datetime import date, timedelta
def call_q(app,method,path,query="",headers=None):
    env={"REQUEST_METHOD":method,"PATH_INFO":path,"QUERY_STRING":query,"SCRIPT_NAME":"","SERVER_NAME":"t","SERVER_PORT":"80","wsgi.input":BytesIO(b""),"wsgi.errors":sys.stderr,"CONTENT_LENGTH":"0"}
    for k,v in (headers or {}).items(): env["HTTP_"+k.upper().replace("-","_")]=v
    status={}; out=b"".join(app.wsgi(env,lambda s,h,e=None:status.update(s=s,h=h)))
    return int(status["s"].split()[0]),dict(status["h"]),out
def test_statement_equation_and_running_balance(app,svc):
    a=accounts(app);cur,sav=a[0],a[1]
    call(app,"POST","/api/v1/transfers/internal",{"debtor_account_id":cur["account_id"],"creditor_account_id":sav["account_id"],"amount_minor":1000,"remittance_information":"move"},{**LILY,"Idempotency-Key":"stmt1"})
    s,h,b=call_q(app,"GET",f"/api/v1/accounts/{cur['account_id']}/statement",headers=LILY)
    st=json.loads(b);assert s==200
    assert st["opening_balance_minor"]==0 and st["closing_balance_minor"]==249000
    assert st["total_credits_minor"]==250000 and st["total_debits_minor"]==1000
    assert st["balance_proof"]["holds"] is True
    assert [e["running_balance_minor"] for e in st["entries"]]==[250000,249000]
    assert st["entries"][1]["counterparty"]["iban"]==sav["iban"]
def test_statement_period_opening_carries_forward(app,svc):
    a=accounts(app);cur=a[0];today=date.today()
    # Period starting tomorrow: opening = full balance, no entries, CLBD=OPBD
    frm=(today+timedelta(days=1)).isoformat();to=(today+timedelta(days=7)).isoformat()
    st=svc.statement(cur["account_id"],frm,to)
    assert st["opening_balance_minor"]==250000 and st["entry_count"]==0
    assert st["closing_balance_minor"]==250000 and st["balance_proof"]["holds"]
    # Invalid period rejected
    s,h,b=call_q(app,"GET",f"/api/v1/accounts/{cur['account_id']}/statement",f"from={to}&to={frm}",LILY)
    assert s==400
def test_statement_camt053_validates_in_mxscope(app,svc):
    a=accounts(app);cur=a[0]
    t=json.loads(call(app,"POST","/api/v1/transfers/external",{"debtor_account_id":cur["account_id"],"creditor_iban":"DE89370400440532013000","creditor_name":"Example GmbH","amount_minor":10000,"remittance_information":"rent"},{**LILY,"Idempotency-Key":"stmt-ext"})[1])
    call(app,"POST",f"/api/v1/transfers/{t['transfer_id']}/simulate-settlement",{"outcome":"returned","reason_code":"AC04"},OPS)
    s,h,b=call_q(app,"GET",f"/api/v1/accounts/{cur['account_id']}/statement/camt053",headers=LILY)
    assert s==200 and b"camt.053.001.08" in b and b"<Cd>OPBD</Cd>" in b and b"<Cd>CLBD</Cd>" in b
    assert "attachment" in h["Content-Disposition"]
    # Validate with MXscope (sibling repo / vendored copy in labs)
    for cand in (os.path.expanduser("~/workspace/mx-message-validator-repo/src"),
                 os.path.expanduser("~/workspace/sushi-labs-repo/vendor")):
        if os.path.isdir(cand) and cand not in sys.path: sys.path.insert(0,cand)
    # Sibling MXscope repo is not present in CI: skip cleanly there,
    # still validate wherever the sibling/vendored copy exists.
    validate_text=pytest.importorskip(
        "mx_message_validator.validator",
        reason="MXscope sibling repo unavailable (expected in CI)").validate_text
    for profile in ("sepa","generic"):
        r=validate_text(b.decode(),profile=profile)
        assert r.message_type=="camt.053.001.08" and r.findings==[], (profile,r.findings)
def test_statement_negative_balance_dbit_indicator(svc):
    # Overdraft account driven negative: CLBD must carry DBIT, equation signed
    c=svc.create_customer("Over Draft","od@example.invalid",("ops","t"),"c")
    svc.kyc_decision(c["customer_id"],"verified",("ops","t"),"c")
    acct=svc.open_account(c["customer_id"],"current",("ops","t"),"c",overdraft_limit_minor=50000)
    lily=svc.accounts_for(1)[0]
    svc.internal_transfer(acct["account_id"],lily["account_id"],20000,"od",("customer",c["customer_id"]),"od1","c")
    st=svc.statement(acct["account_id"])
    assert st["closing_balance_minor"]==-20000 and st["balance_proof"]["holds"]
    xml=svc.statement_camt053(acct["account_id"])
    assert "<Amt Ccy=\"EUR\">200.00</Amt>" in xml and xml.count("<CdtDbtInd>DBIT</CdtDbtInd>")>=2

# ---- slice 3: standing orders (LIL-FR-23) ----
from lilium_bank.standing_orders import next_business_day, next_occurrence
def test_schedule_month_end_clamping():
    # Anchor day survives short months: 31 Jan -> 28 Feb -> 31 Mar
    assert next_occurrence(date(2026,1,31),"monthly",31)==date(2026,2,28)
    assert next_occurrence(date(2026,2,28),"monthly",31)==date(2026,3,31)
    assert next_occurrence(date(2028,1,31),"monthly",31)==date(2028,2,29)
    assert next_occurrence(date(2026,12,28),"weekly")==date(2027,1,4)
    # Friday -> Monday
    assert next_business_day(date(2026,12,25))==date(2026,12,28)
def test_seeded_rent_executes_with_fee_and_rerun_no_double_pay(app,svc):
    a=accounts(app);cur=a[0]
    s,b=call(app,"GET","/api/v1/standing-orders",headers=LILY)
    orders=json.loads(b)["standing_orders"]
    assert s==200 and len(orders)==1
    assert orders[0]["creditor_name"]=="Lilium Lettings"
    assert orders[0]["amount_minor"]==85000 and orders[0]["status"]=="active"
    today=date.today().isoformat()
    s,b=call(app,"POST","/api/v1/standing-orders/run-due",
             {"business_date":today},OPS)
    summary=json.loads(b)
    assert s==200 and summary["executed"]==1 and summary["failed"]==0
    assert summary["attempts"][0]["fee_minor"]==50
    assert summary["attempts"][0]["transfer_state"]=="queued"
    assert svc.balance(cur["account_id"])==250000-85050
    assert svc.trial_balance()==0
    # Re-running the same business date: nothing due, nothing double-paid
    s,b=call(app,"POST","/api/v1/standing-orders/run-due",
             {"business_date":today},OPS)
    assert json.loads(b)["executed"]==0
    assert svc.balance(cur["account_id"])==250000-85050
    ex=svc.standing_order_executions()
    assert len(ex)==1 and ex[0]["status"]=="executed"
    # Next period is one month on, anchored
    so=svc.standing_order(orders[0]["standing_order_id"])
    assert so["next_scheduled_date"]==next_occurrence(
        date.today(),"monthly",date.today().day).isoformat()
def test_internal_standing_order_catch_up(app,svc):
    a=accounts(app);cur,sav=a[0],a[1]
    svc.cancel_standing_order(1,("ops","t"),"c")  # silence seeded rent
    so=svc.create_standing_order(1,cur["account_id"],1000,"weekly",
        "2026-01-05",("customer",1),"c",creditor_id=sav["account_id"],
        remittance="weekly save")
    # Clock jumps three weeks: three periods execute in order
    summary=svc.run_due_standing_orders("2026-01-26",("ops","t"),"c")
    assert summary["executed"]==4  # 5, 12, 19, 26 Jan
    assert svc.balance(cur["account_id"])==250000-4000
    assert svc.balance(sav["account_id"])==1000000+4000
    assert svc.trial_balance()==0
    assert svc.standing_order(so["standing_order_id"])[
        "next_scheduled_date"]=="2026-02-02"
def test_insufficient_funds_retry_then_skip(app,svc):
    a=accounts(app);cur,sav=a[0],a[1]
    svc.cancel_standing_order(1,("ops","t"),"c")
    so=svc.create_standing_order(1,cur["account_id"],999900,"monthly",
        "2026-01-30",("customer",1),"c",creditor_id=sav["account_id"],
        remittance="too big")  # 2026-01-30 is a Friday
    summary=svc.run_due_standing_orders("2026-01-30",("ops","t"),"c")
    assert summary["executed"]==0 and summary["failed"]==1
    assert summary["attempts"][0]["reason_code"]=="AM04"
    state=svc.standing_order(so["standing_order_id"])
    assert state["attempts_for_period"]==1
    assert state["next_attempt_date"]=="2026-02-02"  # next business day
    # Advance past both retries: period skipped, schedule moves on
    summary=svc.run_due_standing_orders("2026-02-10",("ops","t"),"c")
    assert summary["failed"]==2 and summary["skipped"]==1
    history=svc.standing_order_executions(so["standing_order_id"])
    assert [h["status"] for h in reversed(history)]==[
        "failed","failed","failed","skipped"]
    state=svc.standing_order(so["standing_order_id"])
    assert state["next_scheduled_date"]=="2026-02-28"  # anchor 30 clamped
    assert state["attempts_for_period"]==0 and state["status"]=="active"
    assert svc.balance(cur["account_id"])==250000  # nothing posted
    assert svc.trial_balance()==0
def test_retry_succeeds_after_funding(app,svc):
    a=accounts(app);cur,sav=a[0],a[1]
    svc.cancel_standing_order(1,("ops","t"),"c")
    so=svc.create_standing_order(1,cur["account_id"],260000,"monthly",
        "2026-01-15",("customer",1),"c",creditor_id=sav["account_id"])
    summary=svc.run_due_standing_orders("2026-01-15",("ops","t"),"c")
    assert summary["failed"]==1
    svc.internal_transfer(sav["account_id"],cur["account_id"],50000,
        "top up",("customer",1),"topup","c")
    summary=svc.run_due_standing_orders("2026-01-16",("ops","t"),"c")
    assert summary["executed"]==1
    assert summary["attempts"][0]["attempt_no"]==2
    assert svc.balance(cur["account_id"])==250000+50000-260000
def test_cancel_stops_future_and_amend(app,svc):
    a=accounts(app);cur,sav=a[0],a[1]
    s,b=call(app,"POST","/api/v1/standing-orders",
        {"debtor_account_id":cur["account_id"],
         "creditor_account_id":sav["account_id"],"amount_minor":2000,
         "frequency":"weekly","start_date":"2026-02-02",
         "remittance_information":"save"},LILY)
    so=json.loads(b);assert s==201
    s,b=call(app,"PATCH",f"/api/v1/standing-orders/{so['standing_order_id']}",
             {"amount_minor":3000,"frequency":"monthly"},LILY)
    amended=json.loads(b)
    assert s==200 and amended["amount_minor"]==3000
    assert amended["frequency"]=="monthly"
    s,b=call(app,"DELETE",f"/api/v1/standing-orders/{so['standing_order_id']}",
             headers=LILY)
    assert json.loads(b)["status"]=="cancelled"
    svc.cancel_standing_order(1,("ops","t"),"c")
    summary=svc.run_due_standing_orders("2026-06-01",("ops","t"),"c")
    assert summary["executed"]==0 and summary["attempts"]==[]
    assert svc.balance(cur["account_id"])==250000
    # Amending a cancelled order conflicts; audit trail has the story
    s,b=call(app,"PATCH",f"/api/v1/standing-orders/{so['standing_order_id']}",
             {"amount_minor":1},LILY)
    assert s==409
    actions=[r["action"] for r in svc.repo.all(
        "SELECT action FROM audit_log WHERE entity_type='standing_order'")]
    assert "standing_order.created" in actions
    assert "standing_order.amended" in actions
    assert "standing_order.cancelled" in actions
def test_standing_order_end_date_completes(app,svc):
    a=accounts(app);cur,sav=a[0],a[1]
    svc.cancel_standing_order(1,("ops","t"),"c")
    so=svc.create_standing_order(1,cur["account_id"],500,"weekly",
        "2026-03-02",("customer",1),"c",creditor_id=sav["account_id"],
        end_date="2026-03-16")
    summary=svc.run_due_standing_orders("2026-04-01",("ops","t"),"c")
    assert summary["executed"]==3  # 2, 9, 16 Mar then completed
    assert svc.standing_order(so["standing_order_id"])["status"]=="completed"


"""Bottle + Jinja2 web UI and REST /api/v1. Demo auth is explicit and
labelled: session cookie via demo login, or X-Demo-Actor header for tests.
Open Banking TPP auth (OAuth2 client-credentials) lives in
open_banking.py under /api/v1/open-banking (+ /v1 aliases, ADR 0006)."""
import json, logging, os, uuid
from bottle import Bottle, request, response, redirect
from jinja2 import Environment, FileSystemLoader, select_autoescape
from . import __version__, BANK_BIC
from .db import SqliteRepository
from .errors import BankError
from .seed import seed
from .open_banking import register_open_banking
from .service import BankService
logging.basicConfig(level=logging.INFO,format="%(message)s")
TPL=Environment(loader=FileSystemLoader(os.path.join(os.path.dirname(__file__),"templates")),autoescape=select_autoescape(["html"]))
def eur(minor): return f"€{minor/100:,.2f}"
TPL.filters["eur"]=eur
def create_app(db_path=None):
    repo=SqliteRepository(db_path or os.environ.get("LILIUM_DB",":memory:"))
    svc=BankService(repo);seed(svc)
    app=Bottle();app.svc=svc;app.repo=repo
    def corr(): return request.headers.get("X-Correlation-ID") or request.headers.get("X-Request-ID") or uuid.uuid4().hex
    def actor():
        h=request.headers.get("X-Demo-Actor") or request.get_cookie("lilium_actor")
        if h=="ops": return ("ops","ops-demo")
        if h=="lily":
            r=repo.one("SELECT customer_id FROM customer WHERE legal_name='Lily Luu'")
            return ("customer",r["customer_id"])
        return None
    def require_actor():
        a=actor()
        if not a: raise BankError("UNAUTHENTICATED","Demo login required.",401)
        return a
    def require_ops():
        a=require_actor()
        if a[0]!="ops": raise BankError("FORBIDDEN","Ops role required.",403)
        return a
    def own_account(aid):
        a=require_actor();acct=svc.account(aid)
        if a[0]=="ops": return acct
        ids=[x["account_id"] for x in svc.accounts_for(a[1])]
        if aid not in ids: raise BankError("NOT_FOUND","Account not found.",404)
        return acct
    @app.hook("after_request")
    def headers():
        response.headers["X-Correlation-ID"]=getattr(request,"corr",corr())
        response.headers["X-Content-Type-Options"]="nosniff"
    @app.error(404)
    def nf(e): return err(BankError("NOT_FOUND","Not found.",404))
    def err(e):
        response.status=e.status;response.content_type="application/json"
        return json.dumps({"error":{"code":e.code,"message":e.message,"reason_code":e.reason_code,"correlation_id":corr()}})
    def api(fn):
        def wrapped(*a,**k):
            request.corr=corr()
            try: return fn(*a,**k)
            except BankError as e: return err(e)
        return wrapped
    def body():
        try: return request.json or {}
        except Exception: raise BankError("VALIDATION_FAILED","JSON body required.",400)
    def amount(b):
        if "amount_minor" in b: return int(b["amount_minor"])
        if isinstance(b.get("amount"),dict): return int(b["amount"]["amount_minor"])
        raise BankError("VALIDATION_FAILED","amount_minor is required (minor units, never float).",400)
    # API
    @app.get("/api/v1/health")
    @api
    def health():
        response.content_type="application/json"
        return json.dumps({"status":"ok","service":"lilium-bank","version":__version__,"adapter":repo.adapter_name,"bic":BANK_BIC,"trial_balance_minor":svc.trial_balance()})
    @app.post("/api/v1/customers")
    @api
    def create_customer():
        a=require_actor()
        if a[0]!="ops": raise BankError("FORBIDDEN","Ops role required.",403)
        b=body();response.status=201;response.content_type="application/json"
        return json.dumps(svc.create_customer(b["legal_name"],b.get("email",""),a,corr()))
    @app.get("/api/v1/customers/<cid:int>")
    @api
    def get_customer(cid):
        a=require_actor()
        if a[0]=="customer" and a[1]!=cid: raise BankError("NOT_FOUND","Customer not found.",404)
        response.content_type="application/json";return json.dumps(svc.customer(cid))
    @app.post("/api/v1/customers/<cid:int>/kyc-decisions")
    @api
    def kyc(cid):
        a=require_actor()
        if a[0]!="ops": raise BankError("FORBIDDEN","Ops role required.",403)
        response.content_type="application/json";return json.dumps(svc.kyc_decision(cid,body()["decision"],a,corr()))
    @app.post("/api/v1/accounts")
    @api
    def open_account():
        a=require_actor();b=body();response.status=201;response.content_type="application/json"
        return json.dumps(svc.open_account(int(b["customer_id"]),b.get("account_type","current"),a,corr(),int(b.get("overdraft_limit_minor",0))))
    @app.get("/api/v1/accounts")
    @api
    def list_accounts():
        a=require_actor();response.content_type="application/json"
        rows=svc.accounts_for(a[1]) if a[0]=="customer" else [svc.account(r["account_id"]) for r in repo.all("SELECT account_id FROM account WHERE account_type!='internal'")]
        return json.dumps({"accounts":rows})
    @app.get("/api/v1/accounts/<aid:int>")
    @api
    def get_account(aid):
        response.content_type="application/json";return json.dumps(own_account(aid))
    @app.get("/api/v1/accounts/<aid:int>/postings")
    @api
    def get_postings(aid):
        own_account(aid);response.content_type="application/json"
        return json.dumps({"postings":svc.postings(aid,int(request.query.get("limit",50)))})
    @app.get("/api/v1/accounts/<aid:int>/statement")
    @api
    def get_statement(aid):
        own_account(aid);response.content_type="application/json"
        return json.dumps(svc.statement(aid,request.query.get("from") or None,request.query.get("to") or None))
    @app.get("/api/v1/accounts/<aid:int>/statement/camt053")
    @app.get("/api/v1/accounts/<aid:int>/statement.xml")
    @api
    def get_statement_camt053(aid):
        own_account(aid)
        xml=svc.statement_camt053(aid,request.query.get("from") or None,request.query.get("to") or None)
        response.content_type="application/xml"
        response.headers["Content-Disposition"]=f'attachment; filename="lilium-camt053-{aid}.xml"'
        return xml
    @app.post("/api/v1/transfers/internal")
    @api
    def internal():
        a=require_actor();b=body();own_account(int(b["debtor_account_id"]))
        t,replay=svc.internal_transfer(int(b["debtor_account_id"]),int(b["creditor_account_id"]),amount(b),b.get("remittance_information",""),a,request.headers.get("Idempotency-Key"),corr())
        response.status=200 if replay else 201;response.content_type="application/json";return json.dumps(t)
    @app.post("/api/v1/transfers/external")
    @api
    def external():
        a=require_actor();b=body();own_account(int(b["debtor_account_id"]))
        t,replay=svc.external_transfer(int(b["debtor_account_id"]),b["creditor_iban"],b.get("creditor_name",""),amount(b),b.get("remittance_information",""),a,request.headers.get("Idempotency-Key"),corr())
        response.status=200 if replay else 201;response.content_type="application/json";return json.dumps(t)
    @app.get("/api/v1/transfers/<tid:int>")
    @api
    def get_transfer(tid):
        require_actor();response.content_type="application/json";return json.dumps(svc.transfer(tid))
    @app.post("/api/v1/transfers/<tid:int>/simulate-settlement")
    @api
    def simulate(tid):
        a=require_actor();b=body();response.content_type="application/json"
        return json.dumps(svc.simulate_external(tid,b.get("outcome","settled"),a,corr(),b.get("reason_code","AC04")))
    @app.post("/api/v1/transfers/<tid:int>/reverse")
    @api
    def reverse(tid):
        a=require_actor();response.status=201;response.content_type="application/json"
        return json.dumps(svc.reverse_transfer(tid,a,corr()))

    # ---- standing orders (slice 3, LIL-FR-23) ----
    def own_standing_order(so_id):
        a=require_actor();so=svc.standing_order(so_id)
        if a[0]=="customer" and so["customer_id"]!=a[1]:
            raise BankError("NOT_FOUND","Standing order not found.",404)
        return so
    @app.post("/api/v1/standing-orders")
    @api
    def create_so():
        a=require_actor();b=body();own_account(int(b["debtor_account_id"]))
        customer_id=a[1] if a[0]=="customer" else int(b["customer_id"])
        so=svc.create_standing_order(customer_id,int(b["debtor_account_id"]),
            amount(b),b.get("frequency","monthly"),b["start_date"],a,corr(),
            creditor_id=(int(b["creditor_account_id"]) if b.get("creditor_account_id") else None),
            creditor_iban=b.get("creditor_iban"),creditor_name=b.get("creditor_name"),
            remittance=b.get("remittance_information",""),end_date=b.get("end_date"))
        response.status=201;response.content_type="application/json";return json.dumps(so)
    @app.get("/api/v1/standing-orders")
    @api
    def list_so():
        a=require_actor();response.content_type="application/json"
        rows=svc.standing_orders_for(a[1] if a[0]=="customer" else None)
        return json.dumps({"standing_orders":rows,
            "executions":svc.standing_order_executions()})
    @app.get("/api/v1/standing-orders/<so_id:int>")
    @api
    def get_so(so_id):
        so=own_standing_order(so_id);response.content_type="application/json"
        return json.dumps({**so,"executions":svc.standing_order_executions(so_id)})
    @app.patch("/api/v1/standing-orders/<so_id:int>")
    @api
    def amend_so(so_id):
        a=require_actor();own_standing_order(so_id);b=body()
        so=svc.amend_standing_order(so_id,a,corr(),
            amount_minor=(amount(b) if ("amount_minor" in b or "amount" in b) else None),
            creditor_id=(int(b["creditor_account_id"]) if b.get("creditor_account_id") else None),
            creditor_iban=b.get("creditor_iban"),creditor_name=b.get("creditor_name"),
            remittance=b.get("remittance_information"),frequency=b.get("frequency"),
            end_date=b.get("end_date"),clear_end_date=bool(b.get("clear_end_date")))
        response.content_type="application/json";return json.dumps(so)
    @app.delete("/api/v1/standing-orders/<so_id:int>")
    @app.post("/api/v1/standing-orders/<so_id:int>/cancel")
    @api
    def cancel_so(so_id):
        a=require_actor();own_standing_order(so_id)
        response.content_type="application/json"
        return json.dumps(svc.cancel_standing_order(so_id,a,corr()))
    @app.post("/api/v1/standing-orders/run-due")
    @api
    def run_due_so():
        a=require_actor();b=body()
        from datetime import date as _date
        summary=svc.run_due_standing_orders(
            b.get("business_date") or _date.today().isoformat(),a,corr())
        response.content_type="application/json";return json.dumps(summary)
    # ---- ops tooling / reconciliation (LIL-FR-13/27) + COBOL EOD
    # batch (LIL-FR-31). Ops role only (X-Demo-Actor: ops).
    @app.get("/api/v1/reports/reconciliation")
    @app.get("/api/v1/ops/reconciliation")
    @api
    def reconciliation():
        require_ops();response.content_type="application/json"
        return json.dumps(svc.reconciliation_report(
            request.query.get("as_of") or None))
    @app.get("/api/v1/reports/trial-balance")
    @api
    def trial_balance_report():
        require_ops();response.content_type="application/json"
        report=svc.reconciliation_report(request.query.get("as_of") or None)
        return json.dumps({"as_of":report["as_of"],
            "trial_balance":report["trial_balance"],
            "internal_accounts":report["internal_accounts"],
            "healthy":report["healthy"]})
    @app.post("/api/v1/ops/eod-batch")
    @api
    def run_eod():
        a=require_ops();b=body()
        from datetime import date as _date
        run=svc.run_eod_batch(b.get("business_date") or _date.today().isoformat(),a,corr())
        response.status=200 if run["replayed"] else 201
        response.content_type="application/json";return json.dumps(run)
    @app.get("/api/v1/ops/eod-batch/latest")
    @api
    def latest_eod():
        require_ops();response.content_type="application/json"
        return json.dumps({"batch_run":svc.eod_batch_latest()})
    @app.get("/api/v1/ops/eod-batch/<business_date>")
    @api
    def eod_for_date(business_date):
        require_ops();run=svc.eod_batch_for_date(business_date)
        if run is None: raise BankError("NOT_FOUND","No EOD batch run for that business date.",404)
        response.content_type="application/json";return json.dumps(run)
    @app.post("/api/v1/demo/reset")
    @api
    def reset():
        require_actor();repo.reset();seed(svc);response.content_type="application/json"
        return json.dumps({"status":"reset","note":"Synthetic demo data reseeded. Nightly reset also applies in hosted demo."})
    # Open Banking module (LIL-FR-30): /api/v1/open-banking + /v1 aliases
    register_open_banking(app,svc,corr)
    # UI
    @app.get("/lilium-logo.svg")
    def logo():
        response.content_type="image/svg+xml"
        return open(os.path.join(os.path.dirname(__file__),"templates","lilium-logo.svg"),encoding="utf-8").read()
    @app.get("/")
    def home():
        a=actor();accounts=svc.accounts_for(a[1]) if a and a[0]=="customer" else []
        return TPL.get_template("home.html").render(accounts=accounts,logged_in=bool(a),trial=svc.trial_balance())
    @app.get("/login")
    def login():
        response.set_cookie("lilium_actor","lily",path="/");redirect("/")
    @app.get("/login/ops")
    def login_ops():
        response.set_cookie("lilium_actor","ops",path="/");redirect("/ops")
    @app.get("/ops")
    def ops_page():
        a=actor()
        if not a or a[0]!="ops": redirect("/login/ops")
        from datetime import date as _date
        return TPL.get_template("ops.html").render(
            report=svc.reconciliation_report(request.query.get("as_of") or None),
            batch=svc.eod_batch_latest(),
            business_date=request.query.get("business_date") or _date.today().isoformat(),
            result=None,error=None)
    @app.post("/ops")
    def ops_submit():
        a=require_ops();f=request.forms
        from datetime import date as _date
        result=None;error=None;batch=svc.eod_batch_latest()
        try:
            if f.get("action")=="run-eod":
                batch=svc.run_eod_batch(
                    f.get("business_date") or _date.today().isoformat(),a,corr())
                result=(f"EOD {batch['business_date']} "
                        f"({'replayed - nothing posted' if batch['replayed'] else 'completed'}): "
                        f"interest {batch['interest_total_minor']/100:.2f} EUR, "
                        f"fees {batch['fee_total_minor']/100:.2f} EUR, "
                        f"{batch['fee_skipped_count']} skipped. "
                        f"Engine: {batch['engine_label']}.")
        except BankError as e:
            error=f"{e.code} - {e.message}"
        return TPL.get_template("ops.html").render(
            report=svc.reconciliation_report(),
            batch=batch,
            business_date=f.get("business_date") or _date.today().isoformat(),
            result=result,error=error)
    @app.get("/logout")
    def logout():
        response.delete_cookie("lilium_actor",path="/");redirect("/")
    @app.get("/accounts/<aid:int>")
    def account_page(aid):
        try: acct=own_account(aid)
        except BankError: redirect("/login")
        return TPL.get_template("account.html").render(account=acct,postings=svc.postings(aid))
    @app.get("/statements")
    def statements_page():
        a=actor()
        if not a: redirect("/login")
        accounts=svc.accounts_for(a[1]) if a[0]=="customer" else [svc.account(r["account_id"]) for r in repo.all("SELECT account_id FROM account WHERE account_type!='internal'")]
        aid=int(request.query.get("account") or accounts[0]["account_id"])
        own_account(aid)
        stmt=svc.statement(aid,request.query.get("from") or None,request.query.get("to") or None)
        return TPL.get_template("statement.html").render(accounts=accounts,statement=stmt,account_id=aid)
    @app.get("/accounts/<aid:int>/statement.xml")
    def statement_download(aid):
        try: own_account(aid)
        except BankError: redirect("/login")
        response.content_type="application/xml"
        response.headers["Content-Disposition"]=f'attachment; filename="lilium-camt053-{aid}.xml"'
        return svc.statement_camt053(aid,request.query.get("from") or None,request.query.get("to") or None)
    @app.get("/transfer")
    def transfer_page():
        a=actor()
        if not a: redirect("/login")
        return TPL.get_template("transfer.html").render(accounts=svc.accounts_for(a[1]),idem=uuid.uuid4().hex)
    @app.post("/transfer")
    def transfer_submit():
        a=require_actor();f=request.forms
        try:
            if f.get("kind")=="external":
                t,_=svc.external_transfer(int(f["debtor"]),f["creditor_iban"],f.get("creditor_name",""),int(round(float(f["amount"])*100)),f.get("remittance",""),a,f["idem"],corr())
            else:
                t,_=svc.internal_transfer(int(f["debtor"]),int(f["creditor"]),int(round(float(f["amount"])*100)),f.get("remittance",""),a,f["idem"],corr())
            return TPL.get_template("transfer.html").render(accounts=svc.accounts_for(a[1]),idem=uuid.uuid4().hex,result=t)
        except BankError as e:
            return TPL.get_template("transfer.html").render(accounts=svc.accounts_for(a[1]),idem=uuid.uuid4().hex,error=e.message)

    @app.get("/standing-orders")
    def standing_orders_page():
        a=actor()
        if not a: redirect("/login")
        from datetime import date as _date
        accounts=svc.accounts_for(a[1]) if a[0]=="customer" else [svc.account(r["account_id"]) for r in repo.all("SELECT account_id FROM account WHERE account_type!='internal'")]
        return TPL.get_template("standing_orders.html").render(
            accounts=accounts,
            orders=svc.standing_orders_for(a[1] if a[0]=="customer" else None),
            executions=svc.standing_order_executions(),
            business_date=request.query.get("business_date") or _date.today().isoformat(),
            result=None,error=None)
    @app.post("/standing-orders")
    def standing_orders_submit():
        a=require_actor();f=request.forms
        from datetime import date as _date
        result=None;error=None
        try:
            action=f.get("action")
            if action=="create":
                own_account(int(f["debtor"]))
                svc.create_standing_order(a[1],int(f["debtor"]),
                    int(round(float(f["amount"])*100)),f["frequency"],
                    f["start_date"],a,corr(),
                    creditor_id=(int(f["creditor"]) if f.get("kind")=="internal" else None),
                    creditor_iban=(f.get("creditor_iban") if f.get("kind")=="external" else None),
                    creditor_name=(f.get("creditor_name") if f.get("kind")=="external" else None),
                    remittance=f.get("remittance",""),
                    end_date=f.get("end_date") or None)
                result="Standing order created."
            elif action=="amend":
                own_standing_order(int(f["so_id"]))
                svc.amend_standing_order(int(f["so_id"]),a,corr(),
                    amount_minor=int(round(float(f["amount"])*100)),
                    remittance=f.get("remittance",""),
                    frequency=f.get("frequency") or None,
                    end_date=f.get("end_date") or None)
                result="Standing order amended."
            elif action=="cancel":
                own_standing_order(int(f["so_id"]))
                svc.cancel_standing_order(int(f["so_id"]),a,corr())
                result="Standing order cancelled — no future executions."
            elif action=="run-due":
                summary=svc.run_due_standing_orders(
                    f.get("business_date") or _date.today().isoformat(),a,corr())
                result=(f"Batch {summary['business_date']}: "
                        f"{summary['executed']} executed, "
                        f"{summary['failed']} failed, "
                        f"{summary['skipped']} skipped.")
        except BankError as e:
            error=f"{e.code} — {e.message}"
        accounts=svc.accounts_for(a[1]) if a[0]=="customer" else []
        return TPL.get_template("standing_orders.html").render(
            accounts=accounts,
            orders=svc.standing_orders_for(a[1] if a[0]=="customer" else None),
            executions=svc.standing_order_executions(),
            business_date=f.get("business_date") or _date.today().isoformat(),
            result=result,error=error)
    @app.post("/demo/reset")
    def ui_reset():
        repo.reset();seed(svc);redirect("/")
    return app
app=create_app()
if __name__=="__main__":
    app.run(host="0.0.0.0",port=int(os.environ.get("PORT",8080)))


"""Bottle + Jinja2 web UI and REST /api/v1. Demo auth is explicit and
labelled: session cookie via demo login, or X-Demo-Actor header for tests.
Open Banking TPP auth (OAuth2 client-credentials) lives in
open_banking.py under /api/v1/open-banking (+ /v1 aliases, ADR 0006)."""
import json, logging, os, re, uuid
from decimal import Decimal, InvalidOperation
from bottle import Bottle, request, response, redirect
from jinja2 import Environment, FileSystemLoader, select_autoescape
from . import __version__, BANK_BIC
from .db import SqliteRepository
from .errors import BankError
from .seed import seed
from .open_banking import register_open_banking
from .service import BankService, fx_quote
logging.basicConfig(level=logging.INFO,format="%(message)s")
log=logging.getLogger("lilium.app")
_MONEY_RE=re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)$")
def parse_money_minor(text,field="Amount"):
    """Web-form money: decimal string -> integer minor units via
    Decimal, exactly. Never float: non-numeric input, more than two
    decimal places, zero and negatives are validation errors."""
    raw=str(text).strip() if text is not None else ""
    if not _MONEY_RE.match(raw):
        raise BankError("VALIDATION_FAILED",f"{field} must be a number like 125.00.",400)
    try: amount=Decimal(raw)
    except InvalidOperation:
        raise BankError("VALIDATION_FAILED",f"{field} must be a number like 125.00.",400)
    if not amount.is_finite() or -amount.as_tuple().exponent>2:
        raise BankError("VALIDATION_FAILED",f"{field} must have at most two decimal places.",400)
    if amount<=0:
        raise BankError("VALIDATION_FAILED",f"{field} must be positive.",400)
    return int(amount*100)
TPL=Environment(loader=FileSystemLoader(os.path.join(os.path.dirname(__file__),"templates")),autoescape=select_autoescape(["html"]))
def eur(minor): return f"€{minor/100:,.2f}"
def money_fmt(minor,currency="EUR"):
    symbol={"EUR":"€","GBP":"£"}.get(currency,currency+" ")
    sign="-" if minor<0 else ""
    return f"{sign}{symbol}{abs(minor)/100:,.2f}"
TPL.filters["eur"]=eur
TPL.filters["money"]=money_fmt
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
    def visible_accounts(a):
        if a and a[0]=="customer": return svc.accounts_for(a[1])
        return [svc.account(r["account_id"]) for r in repo.all("SELECT account_id FROM account WHERE account_type!='internal'")]
    def form_int(f,field):
        try: return int(f[field])
        except (KeyError,TypeError,ValueError):
            raise BankError("VALIDATION_FAILED",f"{field} is required and must be an integer.",400)
    @app.hook("after_request")
    def headers():
        response.headers["X-Correlation-ID"]=getattr(request,"corr",corr())
        response.headers["X-Content-Type-Options"]="nosniff"
    @app.error(404)
    def nf(e): return err(BankError("NOT_FOUND","Not found.",404))
    @app.error(500)
    def ise(e):
        log.exception(json.dumps({"event":"unhandled_error","path":request.path}))
        if request.path.startswith("/api/") or request.path.startswith("/v1"):
            return err(BankError("INTERNAL_ERROR","Internal error; quote the correlation ID.",500))
        response.content_type="text/html"
        return "<h1>Something went wrong</h1><p>Internal error. Please retry; if it persists, quote the correlation ID from the response headers.</p>"
    def err(e):
        response.status=e.status;response.content_type="application/json"
        return json.dumps({"error":{"code":e.code,"message":e.message,"reason_code":e.reason_code,"correlation_id":corr()}})
    def api(fn):
        def wrapped(*a,**k):
            request.corr=corr()
            try: return fn(*a,**k)
            except BankError as e: return err(e)
            except (KeyError,ValueError,TypeError,AttributeError) as e:
                # Malformed client input is a 400, never an unhandled
                # crash surfacing as a gateway 502.
                log.info(json.dumps({"event":"api.validation_error","detail":str(e),"correlation_id":request.corr}))
                return err(BankError("VALIDATION_FAILED","Request fields are missing or malformed.",400))
            except Exception:
                log.exception(json.dumps({"event":"api.unhandled_error","correlation_id":request.corr}))
                return err(BankError("INTERNAL_ERROR","Internal error; quote the correlation ID.",500))
        return wrapped
    def body():
        try: parsed=request.json
        except Exception: raise BankError("VALIDATION_FAILED","JSON body required.",400)
        if parsed is None: return {}
        if not isinstance(parsed,dict):
            raise BankError("VALIDATION_FAILED","JSON body must be an object.",400)
        return parsed
    def req_int(b,field):
        value=b.get(field)
        if isinstance(value,bool) or not isinstance(value,int):
            raise BankError("VALIDATION_FAILED",f"{field} is required and must be an integer.",400)
        return value
    def amount(b):
        # Minor units as a JSON integer, or a decimal string converted
        # exactly (api-spec section 1). Floats are refused, not rounded.
        if "amount_minor" in b:
            value=b["amount_minor"]
            if isinstance(value,bool) or not isinstance(value,int):
                raise BankError("VALIDATION_FAILED","amount_minor must be an integer (minor units, never float).",400)
            return value
        value=b.get("amount")
        if isinstance(value,dict):
            return amount(value)
        if isinstance(value,str):
            return parse_money_minor(value)
        raise BankError("VALIDATION_FAILED","amount_minor is required (minor units, never float).",400)
    # API
    @app.get("/api/v1/health")
    @api
    def health():
        response.content_type="application/json"
        return json.dumps({"status":"ok","service":"lilium-bank","version":__version__,"adapter":repo.adapter_name,"bic":BANK_BIC,"trial_balance_minor":svc.trial_balance(),"trial_balance_by_currency_minor":svc.trial_balance_by_currency()})
    @app.post("/api/v1/customers")
    @api
    def create_customer():
        a=require_actor()
        if a[0]!="ops": raise BankError("FORBIDDEN","Ops role required.",403)
        b=body()
        if not isinstance(b.get("legal_name"),str) or not b["legal_name"].strip():
            raise BankError("VALIDATION_FAILED","legal_name is required.",400)
        response.status=201;response.content_type="application/json"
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
        response.content_type="application/json";return json.dumps(svc.kyc_decision(cid,body().get("decision"),a,corr()))
    @app.post("/api/v1/accounts")
    @api
    def open_account():
        a=require_actor();b=body();response.status=201;response.content_type="application/json"
        # Role/ownership + overdraft bounds enforced in the service
        # layer; overdraft_limit_minor is passed raw so a float is
        # refused there, never truncated here.
        return json.dumps(svc.open_account(req_int(b,"customer_id"),b.get("account_type","current"),a,corr(),b.get("overdraft_limit_minor",0),currency=b.get("currency","EUR")))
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
        try: limit=min(500,max(1,int(request.query.get("limit",50))))
        except ValueError: raise BankError("VALIDATION_FAILED","limit must be an integer.",400)
        return json.dumps({"postings":svc.postings(aid,limit)})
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
        a=require_actor();b=body();own_account(req_int(b,"debtor_account_id"))
        t,replay=svc.internal_transfer(b["debtor_account_id"],req_int(b,"creditor_account_id"),amount(b),b.get("remittance_information",""),a,request.headers.get("Idempotency-Key"),corr())
        response.status=200 if replay else 201;response.content_type="application/json";return json.dumps(t)
    @app.get("/api/v1/fx/quote")
    @api
    def fx_quote_route():
        require_actor()
        try: amt=int(request.query.get("amount_minor") or "")
        except ValueError: raise BankError("VALIDATION_FAILED","amount_minor must be an integer.",400)
        q=fx_quote((request.query.get("from_currency") or "").upper(),
                   (request.query.get("to_currency") or "").upper(),amt)
        response.content_type="application/json";return json.dumps(q)
    @app.post("/api/v1/transfers/fx")
    @api
    def fx_transfer():
        a=require_actor();b=body();own_account(req_int(b,"debtor_account_id"))
        t,replay=svc.fx_convert(b["debtor_account_id"],req_int(b,"creditor_account_id"),amount(b),b.get("remittance_information",""),a,request.headers.get("Idempotency-Key"),corr())
        response.status=200 if replay else 201;response.content_type="application/json";return json.dumps(t)
    @app.post("/api/v1/transfers/external")
    @api
    def external():
        a=require_actor();b=body();own_account(req_int(b,"debtor_account_id"))
        t,replay=svc.external_transfer(b["debtor_account_id"],b.get("creditor_iban"),b.get("creditor_name",""),amount(b),b.get("remittance_information",""),a,request.headers.get("Idempotency-Key"),corr())
        response.status=200 if replay else 201;response.content_type="application/json";return json.dumps(t)
    @app.get("/api/v1/transfers/<tid:int>")
    @api
    def get_transfer(tid):
        # Ownership enforced in the service layer: a customer reads
        # only transfers on accounts they hold (not-yours is the
        # same 404 as missing); ops/system read any.
        a=require_actor();response.content_type="application/json";return json.dumps(svc.get_transfer(tid,a))
    @app.post("/api/v1/transfers/<tid:int>/simulate-settlement")
    @api
    def simulate(tid):
        a=require_ops();b=body();response.content_type="application/json"
        return json.dumps(svc.simulate_external(tid,b.get("outcome","settled"),a,corr(),b.get("reason_code","AC04")))
    @app.post("/api/v1/transfers/<tid:int>/reverse")
    @api
    def reverse(tid):
        a=require_ops();response.status=201;response.content_type="application/json"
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
        a=require_actor();b=body();own_account(req_int(b,"debtor_account_id"))
        customer_id=a[1] if a[0]=="customer" else req_int(b,"customer_id")
        so=svc.create_standing_order(customer_id,b["debtor_account_id"],
            amount(b),b.get("frequency","monthly"),b.get("start_date"),a,corr(),
            creditor_id=(req_int(b,"creditor_account_id") if b.get("creditor_account_id") else None),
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
            creditor_id=(req_int(b,"creditor_account_id") if b.get("creditor_account_id") else None),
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
        # Ops/system only, enforced in the service layer (customer
        # is 403 there, same check as the web action); anonymous
        # is 401 here.
        a=require_actor();b=body()
        from datetime import date as _date
        summary=svc.run_due_standing_orders(
            b.get("business_date") or _date.today().isoformat(),a,corr())
        response.content_type="application/json";return json.dumps(summary)
    # ---- ops tooling / reconciliation (LIL-FR-13/27) + EOD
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
        # Standalone app: reset is an ops action (it wipes and
        # reseeds all demo data), never anonymous or customer.
        require_ops();repo.reset();seed(svc);response.content_type="application/json"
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
        a=actor()
        if not a or a[0]!="ops": redirect("/login/ops")
        f=request.forms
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
        except Exception:
            log.exception(json.dumps({"event":"ops.unhandled_error"}))
            error="INTERNAL_ERROR - Internal error; please retry."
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
        accounts=visible_accounts(a)
        if not accounts: redirect("/")
        try: aid=int(request.query.get("account") or accounts[0]["account_id"])
        except ValueError: raise BankError("VALIDATION_FAILED","account must be an integer.",400)
        try: own_account(aid)
        except BankError: redirect("/login")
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
        return TPL.get_template("transfer.html").render(accounts=visible_accounts(a),idem=uuid.uuid4().hex)
    @app.post("/transfer")
    def transfer_submit():
        a=actor()
        if not a: redirect("/login")
        f=request.forms
        try:
            # Money via Decimal (parse_money_minor), never float;
            # debtor ownership enforced in the service layer, the
            # same check the API path has always had.
            amount_minor=parse_money_minor(f.get("amount"))
            debtor=form_int(f,"debtor");idem=f.get("idem") or uuid.uuid4().hex
            if f.get("kind")=="fx":
                t,_=svc.fx_convert(debtor,form_int(f,"creditor"),amount_minor,f.get("remittance",""),a,idem,corr())
            elif f.get("kind")=="external":
                t,_=svc.external_transfer(debtor,f.get("creditor_iban"),f.get("creditor_name",""),amount_minor,f.get("remittance",""),a,idem,corr())
            else:
                t,_=svc.internal_transfer(debtor,form_int(f,"creditor"),amount_minor,f.get("remittance",""),a,idem,corr())
            return TPL.get_template("transfer.html").render(accounts=visible_accounts(a),idem=uuid.uuid4().hex,result=t)
        except BankError as e:
            return TPL.get_template("transfer.html").render(accounts=visible_accounts(a),idem=uuid.uuid4().hex,error=e.message)
        except Exception:
            log.exception(json.dumps({"event":"transfer.unhandled_error"}))
            return TPL.get_template("transfer.html").render(accounts=visible_accounts(a),idem=uuid.uuid4().hex,error="Internal error; please retry.")

    @app.get("/standing-orders")
    def standing_orders_page():
        a=actor()
        if not a: redirect("/login")
        from datetime import date as _date
        accounts=visible_accounts(a)
        return TPL.get_template("standing_orders.html").render(
            accounts=accounts,
            orders=svc.standing_orders_for(a[1] if a[0]=="customer" else None),
            executions=svc.standing_order_executions(),
            business_date=request.query.get("business_date") or _date.today().isoformat(),
            result=None,error=None)
    @app.post("/standing-orders")
    def standing_orders_submit():
        a=actor()
        if not a: redirect("/login")
        f=request.forms
        from datetime import date as _date
        result=None;error=None
        try:
            action=f.get("action")
            if action=="create":
                own_account(form_int(f,"debtor"))
                holder=repo.one("SELECT customer_id FROM account_holder WHERE account_id=?",(form_int(f,"debtor"),))
                customer_id=a[1] if a[0]=="customer" else holder["customer_id"]
                svc.create_standing_order(customer_id,form_int(f,"debtor"),
                    parse_money_minor(f.get("amount")),f.get("frequency"),
                    f.get("start_date"),a,corr(),
                    creditor_id=(form_int(f,"creditor") if f.get("kind")=="internal" else None),
                    creditor_iban=(f.get("creditor_iban") if f.get("kind")=="external" else None),
                    creditor_name=(f.get("creditor_name") if f.get("kind")=="external" else None),
                    remittance=f.get("remittance",""),
                    end_date=f.get("end_date") or None)
                result="Standing order created."
            elif action=="amend":
                own_standing_order(form_int(f,"so_id"))
                svc.amend_standing_order(form_int(f,"so_id"),a,corr(),
                    amount_minor=parse_money_minor(f.get("amount")),
                    remittance=f.get("remittance",""),
                    frequency=f.get("frequency") or None,
                    end_date=f.get("end_date") or None)
                result="Standing order amended."
            elif action=="cancel":
                own_standing_order(form_int(f,"so_id"))
                svc.cancel_standing_order(form_int(f,"so_id"),a,corr())
                result="Standing order cancelled — no future executions."
            elif action=="run-due":
                # Ops/system only (service layer); a customer actor
                # gets FORBIDDEN rendered as the form error below
                # and nothing executes.
                summary=svc.run_due_standing_orders(
                    f.get("business_date") or _date.today().isoformat(),a,corr())
                result=(f"Batch {summary['business_date']}: "
                        f"{summary['executed']} executed, "
                        f"{summary['failed']} failed, "
                        f"{summary['skipped']} skipped.")
        except BankError as e:
            error=f"{e.code} — {e.message}"
        except Exception:
            log.exception(json.dumps({"event":"standing_orders.unhandled_error"}))
            error="INTERNAL_ERROR — Internal error; please retry."
        accounts=visible_accounts(a)
        return TPL.get_template("standing_orders.html").render(
            accounts=accounts,
            orders=svc.standing_orders_for(a[1] if a[0]=="customer" else None),
            executions=svc.standing_order_executions(),
            business_date=f.get("business_date") or _date.today().isoformat(),
            result=result,error=error)
    @app.post("/demo/reset")
    def ui_reset():
        # Ops login required in the standalone app: reset wipes and
        # reseeds every demo record, so it is not an anonymous or
        # customer action. Non-ops actors are sent to ops sign-on
        # (the deliberate demo role-picker) and must re-submit.
        a=actor()
        if not a or a[0]!="ops": redirect("/login/ops")
        repo.reset();seed(svc);redirect("/")
    return app
app=create_app()
if __name__=="__main__":
    app.run(host="0.0.0.0",port=int(os.environ.get("PORT",8080)))

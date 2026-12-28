
"""Service layer: all business rules. No HTTP, no SQL dialect leaks beyond repo."""
import hashlib, json, logging, uuid
from datetime import datetime, timezone
from .errors import BankError
from decimal import Decimal, ROUND_HALF_UP
from .iban import GB_SORT_CODE, make_de_iban, make_gb_iban, valid_iban
from .eod_batch import EodBatch
from .ops import OpsReports
from .standing_orders import StandingOrders
from .statements import build_statement, camt053_xml
log=logging.getLogger("lilium")
EXTERNAL_FEE_MINOR=50  # EUR 0.50, visible fee posting (BR-08)
PER_TRANSFER_LIMIT_MINOR=1_000_000  # EUR 10,000 (BR-04)
# Arranged-overdraft ceiling (BR-03): ops may grant up to EUR 5,000.
# No cap was documented before; this is the documented cap now
# (docs/api-spec.md, docs/requirements.md BR-03).
MAX_OVERDRAFT_LIMIT_MINOR=500_000
# --- GBP + FX (slice 6, LIL-FR-32/33, ADR 0008) -----------------------
# Supported account currencies. FX model, deliberately simple and
# visible: a deterministic demo mid rate (EURGBP 0.8500, i.e. EUR 1 =
# GBP 0.85) with a 0.5% spread taken on the customer rate, and NO
# separate conversion fee. The spread is recognised as income in the
# target currency (INT-FX-INCOME-<ccy>); the bank's currency position
# sits in INT-FX-POSITION-<ccy>. Rates are synthetic demo rates, not
# market data, and are labelled as such in every surface.
SUPPORTED_CURRENCIES=("EUR","GBP")
FX_MID_EURGBP=Decimal("0.8500")
FX_SPREAD_BPS=50  # 0.50%
def fx_quote(from_currency,to_currency,amount_minor):
    """Pure quote maths (no DB): mid rate, customer rate after the
    spread, converted amount and spread taken, all minor-unit exact.
    Converted and mid-value amounts round half-up to whole minor
    units; the spread posting is exactly mid_value - converted, so
    any rounding residual lands in spread income and no penny is
    unaccounted (ADR 0008)."""
    require_minor_amount(amount_minor)
    if from_currency not in SUPPORTED_CURRENCIES or to_currency not in SUPPORTED_CURRENCIES:
        raise BankError("VALIDATION_FAILED",f"FX conversion supports {'/'.join(SUPPORTED_CURRENCIES)} only.",400)
    if from_currency==to_currency:
        raise BankError("VALIDATION_FAILED","FX conversion needs two different currencies; use an internal transfer for same-currency moves.",400)
    mid=FX_MID_EURGBP if (from_currency,to_currency)==("EUR","GBP") else (Decimal(1)/FX_MID_EURGBP)
    customer_rate=mid*(Decimal(1)-Decimal(FX_SPREAD_BPS)/Decimal(10000))
    def _round(exact): return int(exact.quantize(Decimal("1"),rounding=ROUND_HALF_UP))
    mid_value=_round(Decimal(amount_minor)*mid)
    converted=_round(Decimal(amount_minor)*customer_rate)
    if converted<=0:
        raise BankError("VALIDATION_FAILED","Amount is too small to convert: it rounds to zero in the target currency.",400)
    return {"from_currency":from_currency,"to_currency":to_currency,
            "amount_minor":amount_minor,
            "mid_rate":str(mid.quantize(Decimal("0.00000001"))),
            "customer_rate":str(customer_rate.quantize(Decimal("0.00000001"))),
            "spread_bps":FX_SPREAD_BPS,"fee_minor":0,
            "mid_value_minor":mid_value,"converted_amount_minor":converted,
            "spread_minor":mid_value-converted,
            "rate_basis":"deterministic demo mid EURGBP 0.8500, synthetic - not market data"}
def require_minor_amount(value,field="Amount"):
    """Money entering the service layer is integer minor units only:
    floats (and bools, strings) are refused, never rounded/truncated."""
    if isinstance(value,bool) or not isinstance(value,int):
        raise BankError("VALIDATION_FAILED",f"{field} must be integer minor units, never a float.",400)
    if value<=0: raise BankError("VALIDATION_FAILED",f"{field} must be positive minor units.",400)
    return value
def actor_role(actor):
    if not actor or not isinstance(actor,(tuple,list)) or len(actor)<2 or not actor[0]:
        raise BankError("UNAUTHENTICATED","An authenticated actor is required.",401)
    return actor[0]
def require_ops_actor(actor):
    if actor_role(actor)!="ops":
        raise BankError("FORBIDDEN","Ops role required.",403)
    return actor
def require_ops_or_system_actor(actor):
    """Batch actions (standing-order run-due): ops from a console/API
    or system from a scheduler, never a customer (403 FORBIDDEN;
    anonymous/malformed actor is 401 via actor_role)."""
    if actor_role(actor) not in ("ops","system"):
        raise BankError("FORBIDDEN","Ops or system role required.",403)
    return actor
def now(): return datetime.now(timezone.utc).isoformat()
def money(minor,currency="EUR"): return {"amount_minor":minor,"currency":currency}
class BankService(StandingOrders,EodBatch,OpsReports):
    def __init__(self,repo): self.repo=repo
    # ---- helpers
    def audit(self,actor,action,entity,eid,before,after,corr,detail=None):
        self.repo.execute("INSERT INTO audit_log(occurred_at,actor_type,actor_id,action,entity_type,entity_id,before_state,after_state,correlation_id,detail) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (now(),actor[0],str(actor[1]),action,entity,str(eid),before,after,corr,json.dumps(detail or {})))
        log.info(json.dumps({"event":action,"entity":entity,"id":str(eid),"correlation_id":corr}))
    def balance(self,account_id):
        r=self.repo.one("SELECT COALESCE(SUM(amount_minor),0) s FROM posting WHERE account_id=?",(account_id,));return r["s"]
    def trial_balance(self):
        r=self.repo.one("SELECT COALESCE(SUM(amount_minor),0) s FROM posting");return r["s"]
    def trial_balance_by_currency(self):
        """Per-currency trial balance (LIL-FR-33): every currency's
        postings must net to zero on their own -- a EUR surplus may
        never hide a GBP hole. Supported currencies always appear,
        even before their first posting."""
        out={ccy:0 for ccy in SUPPORTED_CURRENCIES}
        for r in self.repo.all("SELECT currency,COALESCE(SUM(amount_minor),0) s FROM posting GROUP BY currency"):
            out[r["currency"]]=r["s"]
        return out
    def post_entry(self,entry_type,postings,corr,narrative,reverses=None,value_date=None):
        # Postings are (account_id, amount_minor[, currency]); currency
        # defaults to the account's own currency. An entry must
        # balance PER CURRENCY (FX entries carry both legs plus the
        # position/income accounts), never merely in total.
        legs=[]
        for p in postings:
            acct,amt=p[0],p[1]
            ccy=p[2] if len(p)>2 else None
            if ccy is None:
                row=self.repo.one("SELECT currency FROM account WHERE account_id=?",(acct,))
                if row is None: raise BankError("NOT_FOUND","Account not found.",404)
                ccy=row["currency"]
            legs.append((acct,amt,ccy))
        by_ccy={}
        for _,amt,ccy in legs: by_ccy[ccy]=by_ccy.get(ccy,0)+amt
        if any(v!=0 for v in by_ccy.values()):
            raise BankError("INTERNAL_ERROR","Unbalanced journal entry refused (per-currency check).",500)
        cur=self.repo.execute("INSERT INTO journal_entry(entry_type,value_date,booking_timestamp,correlation_id,reverses_entry_id,narrative) VALUES(?,?,?,?,?,?)",
            (entry_type,value_date or now()[:10],now(),corr,reverses,narrative));eid=cur.lastrowid
        for i,(acct,amt,ccy) in enumerate(legs,1):
            self.repo.execute("INSERT INTO posting(entry_id,account_id,amount_minor,currency,sequence_no) VALUES(?,?,?,?,?)",(eid,acct,amt,ccy,i))
        return eid
    def internal_account(self,number):
        return self.repo.one("SELECT * FROM account WHERE account_number=?",(number,))
    def _internal_account_id(self,number):
        row=self.internal_account(number)
        if row is None:
            raise BankError("INTERNAL_ERROR",f"Internal account {number} is not seeded.",500)
        return row["account_id"]
    def _check_debtor_owner(self,actor,debtor_id):
        """Ownership, enforced in the service layer so every channel
        (web form, REST API, wrappers) inherits it. A customer actor
        may only debit an account they hold (not-yours reads as
        not-found, api-spec section 1). Ops is exempt, matching the
        API's existing own_account behaviour; system (standing-order
        batch) and tpp (PIS, SCA-authorised by the PSU) act under
        their own mandates and are likewise not customer actors."""
        role=actor_role(actor)
        if role in ("ops","system","tpp"): return
        if role!="customer":
            raise BankError("FORBIDDEN","This actor role cannot debit accounts.",403)
        row=self.repo.one("SELECT 1 FROM account_holder WHERE account_id=? AND customer_id=?",(debtor_id,actor[1]))
        if row is None: raise BankError("NOT_FOUND","Account not found.",404)
    # ---- customers/accounts
    def create_customer(self,name,email,actor,corr):
        num="CUS-"+uuid.uuid4().hex[:8].upper()
        with self.repo.transaction():
            cur=self.repo.execute("INSERT INTO customer(customer_number,legal_name,email,status,kyc_status,created_at) VALUES(?,?,?,'active','pending',?)",(num,name,email,now()))
            cid=cur.lastrowid;self.audit(actor,"customer.registered","customer",cid,None,"pending",corr);return self.customer(cid)
    def customer(self,cid):
        r=self.repo.one("SELECT * FROM customer WHERE customer_id=?",(cid,))
        if not r: raise BankError("NOT_FOUND","Customer not found.",404)
        return dict(r)
    def kyc_decision(self,cid,decision,actor,corr):
        if decision not in ("verified","rejected"): raise BankError("VALIDATION_FAILED","Decision must be verified or rejected.",400)
        with self.repo.transaction():
            c=self.customer(cid)
            self.repo.execute("INSERT INTO kyc_check(customer_id,check_type,result,evidence_reference,decided_by,decided_at) VALUES(?,?,?,?,?,?)",(cid,"identity-document",decision,"SYNTHETIC-EVIDENCE",str(actor[1]),now()))
            self.repo.execute("UPDATE customer SET kyc_status=? WHERE customer_id=?",(decision,cid))
            self.audit(actor,"customer.kyc_decision","customer",cid,c["kyc_status"],decision,corr);return self.customer(cid)
    def open_account(self,customer_id,account_type,actor,corr,overdraft_limit_minor=0,currency="EUR"):
        # Role/ownership (BR-03, api-spec): a customer may open an
        # account only for themselves and only with the default
        # no-overdraft limit; opening for someone else or granting an
        # arranged overdraft is an ops decision.
        role=actor_role(actor)
        if isinstance(overdraft_limit_minor,bool) or not isinstance(overdraft_limit_minor,int):
            raise BankError("VALIDATION_FAILED","overdraft_limit_minor must be integer minor units, never a float.",400)
        if not 0<=overdraft_limit_minor<=MAX_OVERDRAFT_LIMIT_MINOR:
            raise BankError("VALIDATION_FAILED",f"Overdraft limit must be between 0 and {MAX_OVERDRAFT_LIMIT_MINOR} minor units (EUR 5,000).",400)
        if role=="customer":
            try: own=int(actor[1])==int(customer_id)
            except (TypeError,ValueError): own=False
            if not own: raise BankError("FORBIDDEN","Customers can only open accounts for themselves; opening for someone else requires the ops role.",403)
            if overdraft_limit_minor>0: raise BankError("FORBIDDEN","An arranged overdraft limit requires the ops role.",403)
        elif role!="ops":
            raise BankError("FORBIDDEN","Account opening requires a customer (own account) or ops actor.",403)
        if account_type not in ("current","savings"): raise BankError("VALIDATION_FAILED","Account type must be current or savings.",400)
        currency=str(currency or "EUR").upper()
        if currency not in SUPPORTED_CURRENCIES:
            raise BankError("VALIDATION_FAILED",f"Currency must be one of {'/'.join(SUPPORTED_CURRENCIES)}.",400)
        with self.repo.transaction():
            c=self.customer(customer_id)
            if c["kyc_status"]!="verified": raise BankError("KYC_NOT_VERIFIED","Account opening requires verified KYC.",422)
            seq=self.repo.one("SELECT COUNT(*) n FROM account WHERE account_type!='internal'")["n"]+1001
            if currency=="GBP":
                # UK shape: fictional sort code + 8-digit account
                # number, GB IBAN (bank identifier LILM).
                number=str(seq).zfill(8);iban=make_gb_iban(number);sort_code=GB_SORT_CODE
            else:
                number=str(seq).zfill(10);iban=make_de_iban(number);sort_code=None
            cur=self.repo.execute("INSERT INTO account(account_number,iban,account_type,currency,status,overdraft_limit_minor,opened_at,sort_code) VALUES(?,?,?,?,'open',?,?,?)",(number,iban,account_type,currency,overdraft_limit_minor,now(),sort_code))
            aid=cur.lastrowid
            self.repo.execute("INSERT INTO account_holder VALUES(?,?,?)",(aid,customer_id,"primary"))
            self.audit(actor,"account.opened","account",aid,None,"open",corr,{"currency":currency});return self.account(aid)
    def account(self,aid):
        r=self.repo.one("SELECT * FROM account WHERE account_id=?",(aid,))
        if not r: raise BankError("NOT_FOUND","Account not found.",404)
        d=dict(r);bal=self.balance(aid)
        d["balance"]=money(bal,d["currency"]);d["available_balance"]=money(bal+d["overdraft_limit_minor"],d["currency"]);return d
    def accounts_for(self,customer_id):
        rows=self.repo.all("SELECT a.account_id FROM account a JOIN account_holder h ON h.account_id=a.account_id WHERE h.customer_id=? ORDER BY a.account_id",(customer_id,))
        return [self.account(r["account_id"]) for r in rows]
    def postings(self,aid,limit=50):
        rows=self.repo.all("SELECT p.*,j.entry_type,j.narrative,j.booking_timestamp FROM posting p JOIN journal_entry j ON j.entry_id=p.entry_id WHERE p.account_id=? ORDER BY p.posting_id DESC LIMIT ?",(aid,limit))
        return [dict(r) for r in rows]
    # ---- transfers
    def _check_debtor(self,aid,total):
        a=self.account(aid)
        if a["status"]=="frozen": raise BankError("ACCOUNT_FROZEN","Debtor account is frozen.",422)
        if a["status"]=="closed": raise BankError("ACCOUNT_CLOSED","Debtor account is closed.",422)
        if total>PER_TRANSFER_LIMIT_MINOR: raise BankError("LIMIT_EXCEEDED","Per-transfer limit exceeded.",422)
        if self.balance(aid)+a["overdraft_limit_minor"]<total:
            raise BankError("INSUFFICIENT_FUNDS","Available balance is below the transfer amount.",422,reason_code="AM04")
        return a
    def _idem(self,actor,key,payload):
        if not key: raise BankError("VALIDATION_FAILED","Idempotency-Key header is required.",400)
        h=hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()
        r=self.repo.one("SELECT * FROM idempotency_key WHERE actor_id=? AND idempotency_key=?",(str(actor[1]),key))
        if r:
            if r["request_hash"]!=h: raise BankError("IDEMPOTENCY_CONFLICT","Same idempotency key with a different request.",409)
            return self.transfer(r["transfer_id"]),h
        return None,h
    def _store_idem(self,actor,key,h,tid):
        self.repo.execute("INSERT INTO idempotency_key VALUES(?,?,?,?,?)",(str(actor[1]),key,h,tid,now()))
    def transfer(self,tid):
        # Raw internal accessor (idempotency replay, settle/reverse,
        # Open Banking PIS status). External reads must go through
        # get_transfer(), which authorises the actor.
        r=self.repo.one("SELECT * FROM transfer WHERE transfer_id=?",(tid,))
        if not r: raise BankError("NOT_FOUND","Transfer not found.",404)
        d=dict(r);d["amount"]=money(d["amount_minor"],d["currency"]);d["fee"]=money(d["fee_minor"],d["currency"])
        if d.get("converted_amount_minor") is not None:
            d["converted_amount"]=money(d["converted_amount_minor"],d["converted_currency"])
            d["fx"]={"mid_rate":d["fx_mid_rate"],"customer_rate":d["fx_customer_rate"],
                     "spread_bps":d["fx_spread_bps"],
                     "spread":money(d["spread_minor"],d["converted_currency"]),
                     "fee":money(d["fee_minor"],d["currency"]),
                     "rate_basis":"deterministic demo mid EURGBP 0.8500, synthetic - not market data"}
        return d
    def get_transfer(self,tid,actor):
        """Authorised transfer read, enforced in the service layer so
        every channel shares it. Ops/system may read any transfer; a
        customer only one where they hold the debtor or the creditor
        account (external transfers have no creditor account, so only
        the debtor side qualifies). An unrelated customer gets the
        same 404 NOT_FOUND shape as a missing transfer -- not-yours
        reads as not-found, matching account/customer/standing-order
        reads (api-spec section 1), so IDs cannot be probed. Other
        roles (e.g. tpp, whose mandate is the Open Banking surface)
        are 403 FORBIDDEN; anonymous is 401."""
        role=actor_role(actor)
        t=self.transfer(tid)
        if role in ("ops","system"): return t
        if role!="customer":
            raise BankError("FORBIDDEN","This actor role cannot read transfers.",403)
        try: cid=int(actor[1])
        except (TypeError,ValueError): cid=None
        row=self.repo.one("SELECT 1 FROM account_holder WHERE customer_id=? AND account_id IN (?,?)",
            (cid,t["debtor_account_id"],t["creditor_account_id"]))
        if row is None: raise BankError("NOT_FOUND","Transfer not found.",404)
        return t
    def internal_transfer(self,debtor_id,creditor_id,amount_minor,remittance,actor,key,corr):
        # Whole operation in one BEGIN IMMEDIATE transaction: ownership
        # + idempotency + balance check + journal postings + transfer
        # row + idempotency record + audit commit or roll back as one,
        # and concurrent transfers serialise on the write lock, so the
        # balance check cannot race the posting (no overspend).
        require_minor_amount(amount_minor)
        if debtor_id==creditor_id: raise BankError("VALIDATION_FAILED","Debtor and creditor accounts differ.",400)
        payload={"type":"internal","debtor":debtor_id,"creditor":creditor_id,"amount":amount_minor,"remittance":remittance}
        with self.repo.transaction():
            self._check_debtor_owner(actor,debtor_id)
            replay,h=self._idem(actor,key,payload)
            if replay: return replay,True
            debtor=self._check_debtor(debtor_id,amount_minor);creditor=self.account(creditor_id)
            if debtor["currency"]!=creditor["currency"]:
                raise BankError("CURRENCY_MISMATCH",f"Internal transfer is same-currency only ({debtor['currency']} -> {creditor['currency']} needs an FX conversion).",422)
            eid=self.post_entry("transfer",[(debtor_id,-amount_minor),(creditor_id,amount_minor)],corr,remittance or "Internal transfer")
            cur=self.repo.execute("INSERT INTO transfer(transfer_type,debtor_account_id,creditor_account_id,amount_minor,currency,remittance_information,end_to_end_reference,state,journal_entry_id,correlation_id,created_at) VALUES('internal',?,?,?,?,?,?,'settled',?,?,?)",
                (debtor_id,creditor_id,amount_minor,debtor["currency"],remittance,"E2E-"+uuid.uuid4().hex[:12].upper(),eid,corr,now()))
            tid=cur.lastrowid;self._store_idem(actor,key,h,tid)
            self.audit(actor,"transfer.internal.settled","transfer",tid,None,"settled",corr,{"amount_minor":amount_minor})
            return self.transfer(tid),False
    def external_transfer(self,debtor_id,creditor_iban,creditor_name,amount_minor,remittance,actor,key,corr):
        require_minor_amount(amount_minor)
        if not valid_iban(creditor_iban): raise BankError("INVALID_IBAN","Creditor IBAN failed mod-97 validation.",422,reason_code="AC01")
        payload={"type":"external","debtor":debtor_id,"iban":creditor_iban,"name":creditor_name,"amount":amount_minor,"remittance":remittance}
        fee=EXTERNAL_FEE_MINOR;total=amount_minor+fee
        with self.repo.transaction():
            self._check_debtor_owner(actor,debtor_id)
            replay,h=self._idem(actor,key,payload)
            if replay: return replay,True
            debtor=self._check_debtor(debtor_id,total)
            if debtor["currency"]!="EUR":
                raise BankError("CURRENCY_NOT_SUPPORTED","External payments are EUR SEPA-style only; GBP sort-code payments are not supported yet - convert to EUR first.",422)
            suspense=self._internal_account_id("INT-SUSPENSE");fee_acct=self._internal_account_id("INT-FEE-INCOME")
            eid=self.post_entry("transfer",[(debtor_id,-total),(suspense,amount_minor),(fee_acct,fee)],corr,remittance or "External SEPA-style transfer (fee EUR 0.50)")
            cur=self.repo.execute("INSERT INTO transfer(transfer_type,debtor_account_id,creditor_iban,creditor_name,amount_minor,fee_minor,currency,remittance_information,end_to_end_reference,state,journal_entry_id,correlation_id,created_at) VALUES('external_sepa',?,?,?,?,?,'EUR',?,?,'queued',?,?,?)",
                (debtor_id,"".join(str(creditor_iban).split()).upper(),creditor_name,amount_minor,fee,remittance,"E2E-"+uuid.uuid4().hex[:12].upper(),eid,corr,now()))
            tid=cur.lastrowid;self._store_idem(actor,key,h,tid)
            self.audit(actor,"transfer.external.queued","transfer",tid,None,"queued",corr,{"amount_minor":amount_minor,"fee_minor":fee})
            return self.transfer(tid),False
    def fx_convert(self,debtor_id,creditor_id,amount_minor,remittance,actor,key,corr):
        """FX conversion between two accounts of different currencies
        (slice 6, LIL-FR-33). One atomic entry, balanced per
        currency: source leg Dr customer / Cr INT-FX-POSITION-<src>;
        target leg Dr INT-FX-POSITION-<tgt> at mid value, Cr customer
        at the customer rate, Cr INT-FX-INCOME-<tgt> the spread.
        No separate fee. Ownership, idempotency, funds and limits
        behave exactly as internal transfers."""
        require_minor_amount(amount_minor)
        if debtor_id==creditor_id: raise BankError("VALIDATION_FAILED","Debtor and creditor accounts differ.",400)
        payload={"type":"fx_conversion","debtor":debtor_id,"creditor":creditor_id,"amount":amount_minor,"remittance":remittance}
        with self.repo.transaction():
            self._check_debtor_owner(actor,debtor_id)
            replay,h=self._idem(actor,key,payload)
            if replay: return replay,True
            debtor=self._check_debtor(debtor_id,amount_minor);creditor=self.account(creditor_id)
            if creditor["status"] in ("frozen","closed"):
                raise BankError("ACCOUNT_"+creditor["status"].upper(),f"Creditor account is {creditor['status']}.",422)
            q=fx_quote(debtor["currency"],creditor["currency"],amount_minor)
            src,tgt=debtor["currency"],creditor["currency"]
            pos_src=self._internal_account_id(f"INT-FX-POSITION-{src}")
            pos_tgt=self._internal_account_id(f"INT-FX-POSITION-{tgt}")
            income=self._internal_account_id(f"INT-FX-INCOME-{tgt}")
            legs=[(debtor_id,-amount_minor,src),(pos_src,amount_minor,src),
                  (pos_tgt,-q["mid_value_minor"],tgt),
                  (creditor_id,q["converted_amount_minor"],tgt)]
            if q["spread_minor"]: legs.append((income,q["spread_minor"],tgt))
            eid=self.post_entry("fx_conversion",legs,corr,
                remittance or f"FX conversion {src}->{tgt} at {q['customer_rate']} (demo mid {q['mid_rate']}, spread {q['spread_bps']}bps, no fee)")
            cur=self.repo.execute("INSERT INTO transfer(transfer_type,debtor_account_id,creditor_account_id,amount_minor,fee_minor,currency,remittance_information,end_to_end_reference,state,journal_entry_id,correlation_id,created_at,fx_mid_rate,fx_customer_rate,fx_spread_bps,converted_amount_minor,converted_currency,spread_minor) VALUES('fx_conversion',?,?,?,0,?,?,?,'settled',?,?,?,?,?,?,?,?,?)",
                (debtor_id,creditor_id,amount_minor,src,remittance,"E2E-"+uuid.uuid4().hex[:12].upper(),eid,corr,now(),q["mid_rate"],q["customer_rate"],q["spread_bps"],q["converted_amount_minor"],tgt,q["spread_minor"]))
            tid=cur.lastrowid;self._store_idem(actor,key,h,tid)
            self.audit(actor,"transfer.fx.settled","transfer",tid,None,"settled",corr,
                {"amount_minor":amount_minor,"currency":src,"converted_amount_minor":q["converted_amount_minor"],"converted_currency":tgt,"customer_rate":q["customer_rate"],"spread_minor":q["spread_minor"]})
            return self.transfer(tid),False
    def simulate_external(self,tid,outcome,actor,corr,reason_code="AC04"):
        # Settlement/return simulation is an ops action (api-spec
        # slice 2: "ops role"), enforced here, not only in app.py.
        require_ops_actor(actor)
        if outcome not in ("settled","returned"):
            raise BankError("VALIDATION_FAILED","Outcome must be settled or returned.",400)
        with self.repo.transaction():
            t=self.transfer(tid)
            if t["transfer_type"]!="external_sepa" or t["state"]!="queued":
                raise BankError("TRANSFER_STATE_CONFLICT","Only queued external transfers can be simulated.",409)
            suspense=self._internal_account_id("INT-SUSPENSE")
            if outcome=="settled":
                settle=self._internal_account_id("INT-SETTLEMENT")
                self.post_entry("transfer",[(suspense,-t["amount_minor"]),(settle,t["amount_minor"])],corr,"External settlement (simulation)")
                self.repo.execute("UPDATE transfer SET state='settled' WHERE transfer_id=?",(tid,))
            else:
                self.post_entry("reversal",[(suspense,-t["amount_minor"]),(t["debtor_account_id"],t["amount_minor"])],corr,f"External return {reason_code} (fee retained)",reverses=t["journal_entry_id"])
                self.repo.execute("UPDATE transfer SET state='returned',reason_code=? WHERE transfer_id=?",(reason_code,tid))
            self.audit(actor,f"transfer.external.{outcome}","transfer",tid,"queued",outcome,corr)
            return self.transfer(tid)
    def reverse_transfer(self,tid,actor,corr):
        require_ops_actor(actor)
        with self.repo.transaction():
            t=self.transfer(tid)
            if t["transfer_type"]!="internal" or t["state"]!="settled":
                raise BankError("TRANSFER_STATE_CONFLICT","Only settled internal transfers can be reversed here.",409)
            eid=self.post_entry("reversal",[(t["creditor_account_id"],-t["amount_minor"]),(t["debtor_account_id"],t["amount_minor"])],corr,"Reversal of transfer "+str(tid),reverses=t["journal_entry_id"])
            cur=self.repo.execute("INSERT INTO transfer(transfer_type,debtor_account_id,creditor_account_id,amount_minor,currency,remittance_information,end_to_end_reference,state,journal_entry_id,reverses_transfer_id,correlation_id,created_at) VALUES('internal',?,?,?,?,?,?,'settled',?,?,?,?)",
                (t["creditor_account_id"],t["debtor_account_id"],t["amount_minor"],t["currency"],"Reversal","E2E-"+uuid.uuid4().hex[:12].upper(),eid,tid,corr,now()))
            self.repo.execute("UPDATE transfer SET state='returned',reason_code='CUST' WHERE transfer_id=?",(tid,))
            self.audit(actor,"transfer.reversed","transfer",tid,"settled","returned",corr)
            return self.transfer(cur.lastrowid)

    # ---- statements (slice 2, LIL-FR-25/26)
    def statement(self,account_id,date_from=None,date_to=None):
        return build_statement(self,account_id,date_from,date_to)
    def statement_camt053(self,account_id,date_from=None,date_to=None):
        return camt053_xml(self.statement(account_id,date_from,date_to))

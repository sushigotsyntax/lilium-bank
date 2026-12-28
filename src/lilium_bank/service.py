
"""Service layer: all business rules. No HTTP, no SQL dialect leaks beyond repo."""
import hashlib, json, logging, uuid
from datetime import datetime, timezone
from .errors import BankError
from .iban import make_de_iban, valid_iban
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
    def post_entry(self,entry_type,postings,corr,narrative,reverses=None,value_date=None):
        if sum(p[1] for p in postings)!=0: raise BankError("INTERNAL_ERROR","Unbalanced journal entry refused.",500)
        cur=self.repo.execute("INSERT INTO journal_entry(entry_type,value_date,booking_timestamp,correlation_id,reverses_entry_id,narrative) VALUES(?,?,?,?,?,?)",
            (entry_type,value_date or now()[:10],now(),corr,reverses,narrative));eid=cur.lastrowid
        for i,(acct,amt) in enumerate(postings,1):
            self.repo.execute("INSERT INTO posting(entry_id,account_id,amount_minor,currency,sequence_no) VALUES(?,?,?,?,?)",(eid,acct,amt,"EUR",i))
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
    def open_account(self,customer_id,account_type,actor,corr,overdraft_limit_minor=0):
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
        with self.repo.transaction():
            c=self.customer(customer_id)
            if c["kyc_status"]!="verified": raise BankError("KYC_NOT_VERIFIED","Account opening requires verified KYC.",422)
            seq=self.repo.one("SELECT COUNT(*) n FROM account WHERE account_type!='internal'")["n"]+1001
            number=str(seq).zfill(10);iban=make_de_iban(number)
            cur=self.repo.execute("INSERT INTO account(account_number,iban,account_type,currency,status,overdraft_limit_minor,opened_at) VALUES(?,?,?,'EUR','open',?,?)",(number,iban,account_type,overdraft_limit_minor,now()))
            aid=cur.lastrowid
            self.repo.execute("INSERT INTO account_holder VALUES(?,?,?)",(aid,customer_id,"primary"))
            self.audit(actor,"account.opened","account",aid,None,"open",corr);return self.account(aid)
    def account(self,aid):
        r=self.repo.one("SELECT * FROM account WHERE account_id=?",(aid,))
        if not r: raise BankError("NOT_FOUND","Account not found.",404)
        d=dict(r);bal=self.balance(aid)
        d["balance"]=money(bal);d["available_balance"]=money(bal+d["overdraft_limit_minor"]);return d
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
        r=self.repo.one("SELECT * FROM transfer WHERE transfer_id=?",(tid,))
        if not r: raise BankError("NOT_FOUND","Transfer not found.",404)
        d=dict(r);d["amount"]=money(d["amount_minor"]);d["fee"]=money(d["fee_minor"]);return d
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
            self._check_debtor(debtor_id,amount_minor);self.account(creditor_id)
            eid=self.post_entry("transfer",[(debtor_id,-amount_minor),(creditor_id,amount_minor)],corr,remittance or "Internal transfer")
            cur=self.repo.execute("INSERT INTO transfer(transfer_type,debtor_account_id,creditor_account_id,amount_minor,currency,remittance_information,end_to_end_reference,state,journal_entry_id,correlation_id,created_at) VALUES('internal',?,?,?,'EUR',?,?,'settled',?,?,?)",
                (debtor_id,creditor_id,amount_minor,remittance,"E2E-"+uuid.uuid4().hex[:12].upper(),eid,corr,now()))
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
            self._check_debtor(debtor_id,total)
            suspense=self._internal_account_id("INT-SUSPENSE");fee_acct=self._internal_account_id("INT-FEE-INCOME")
            eid=self.post_entry("transfer",[(debtor_id,-total),(suspense,amount_minor),(fee_acct,fee)],corr,remittance or "External SEPA-style transfer (fee EUR 0.50)")
            cur=self.repo.execute("INSERT INTO transfer(transfer_type,debtor_account_id,creditor_iban,creditor_name,amount_minor,fee_minor,currency,remittance_information,end_to_end_reference,state,journal_entry_id,correlation_id,created_at) VALUES('external_sepa',?,?,?,?,?,'EUR',?,?,'queued',?,?,?)",
                (debtor_id,"".join(str(creditor_iban).split()).upper(),creditor_name,amount_minor,fee,remittance,"E2E-"+uuid.uuid4().hex[:12].upper(),eid,corr,now()))
            tid=cur.lastrowid;self._store_idem(actor,key,h,tid)
            self.audit(actor,"transfer.external.queued","transfer",tid,None,"queued",corr,{"amount_minor":amount_minor,"fee_minor":fee})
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
            cur=self.repo.execute("INSERT INTO transfer(transfer_type,debtor_account_id,creditor_account_id,amount_minor,currency,remittance_information,end_to_end_reference,state,journal_entry_id,reverses_transfer_id,correlation_id,created_at) VALUES('internal',?,?,?,'EUR',?,?,'settled',?,?,?,?)",
                (t["creditor_account_id"],t["debtor_account_id"],t["amount_minor"],"Reversal","E2E-"+uuid.uuid4().hex[:12].upper(),eid,tid,corr,now()))
            self.repo.execute("UPDATE transfer SET state='returned',reason_code='CUST' WHERE transfer_id=?",(tid,))
            self.audit(actor,"transfer.reversed","transfer",tid,"settled","returned",corr)
            return self.transfer(cur.lastrowid)

    # ---- statements (slice 2, LIL-FR-25/26)
    def statement(self,account_id,date_from=None,date_to=None):
        return build_statement(self,account_id,date_from,date_to)
    def statement_camt053(self,account_id,date_from=None,date_to=None):
        return camt053_xml(self.statement(account_id,date_from,date_to))

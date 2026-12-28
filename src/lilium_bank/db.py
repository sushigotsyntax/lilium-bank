
"""Repository adapter interface. SQLite demo adapter implements the same
logical model as Oracle target (ADR 0003); service layer depends only on
this interface, so OracleRepository can replace it without rule changes."""
import sqlite3, threading
from contextlib import contextmanager
SCHEMA="""
CREATE TABLE IF NOT EXISTS customer(customer_id INTEGER PRIMARY KEY,customer_number TEXT UNIQUE,legal_name TEXT,email TEXT,status TEXT,kyc_status TEXT,created_at TEXT);
CREATE TABLE IF NOT EXISTS kyc_check(kyc_check_id INTEGER PRIMARY KEY,customer_id INTEGER,check_type TEXT,result TEXT,evidence_reference TEXT,decided_by TEXT,decided_at TEXT);
CREATE TABLE IF NOT EXISTS account(account_id INTEGER PRIMARY KEY,account_number TEXT UNIQUE,iban TEXT UNIQUE,bic TEXT DEFAULT 'LILMDEFFXXX',account_type TEXT,currency TEXT,status TEXT,overdraft_limit_minor INTEGER DEFAULT 0,opened_at TEXT,sort_code TEXT);
CREATE TABLE IF NOT EXISTS account_holder(account_id INTEGER,customer_id INTEGER,role TEXT,PRIMARY KEY(account_id,customer_id));
CREATE TABLE IF NOT EXISTS journal_entry(entry_id INTEGER PRIMARY KEY,entry_type TEXT,value_date TEXT,booking_timestamp TEXT,correlation_id TEXT,reverses_entry_id INTEGER,narrative TEXT);
CREATE TABLE IF NOT EXISTS posting(posting_id INTEGER PRIMARY KEY,entry_id INTEGER,account_id INTEGER,amount_minor INTEGER,currency TEXT,sequence_no INTEGER,UNIQUE(entry_id,sequence_no));
CREATE TABLE IF NOT EXISTS transfer(transfer_id INTEGER PRIMARY KEY,transfer_type TEXT,debtor_account_id INTEGER,creditor_account_id INTEGER,creditor_iban TEXT,creditor_name TEXT,amount_minor INTEGER,fee_minor INTEGER DEFAULT 0,currency TEXT,remittance_information TEXT,end_to_end_reference TEXT,state TEXT,reason_code TEXT,journal_entry_id INTEGER,reverses_transfer_id INTEGER,correlation_id TEXT,created_at TEXT,fx_mid_rate TEXT,fx_customer_rate TEXT,fx_spread_bps INTEGER,converted_amount_minor INTEGER,converted_currency TEXT,spread_minor INTEGER);
CREATE TABLE IF NOT EXISTS idempotency_key(actor_id TEXT,idempotency_key TEXT,request_hash TEXT,transfer_id INTEGER,created_at TEXT,PRIMARY KEY(actor_id,idempotency_key));
CREATE TABLE IF NOT EXISTS standing_order(standing_order_id INTEGER PRIMARY KEY,customer_id INTEGER,debtor_account_id INTEGER,creditor_account_id INTEGER,creditor_iban TEXT,creditor_name TEXT,amount_minor INTEGER,currency TEXT,remittance_information TEXT,frequency TEXT,anchor_day INTEGER,start_date TEXT,end_date TEXT,next_scheduled_date TEXT,next_attempt_date TEXT,attempts_for_period INTEGER DEFAULT 0,status TEXT,created_at TEXT,updated_at TEXT,cancelled_at TEXT);
CREATE TABLE IF NOT EXISTS standing_order_execution(execution_id INTEGER PRIMARY KEY,standing_order_id INTEGER,scheduled_date TEXT,attempt_date TEXT,attempt_no INTEGER,status TEXT,reason_code TEXT,detail TEXT,transfer_id INTEGER,created_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS so_one_success_per_period ON standing_order_execution(standing_order_id,scheduled_date) WHERE status='executed';
CREATE TABLE IF NOT EXISTS tpp_client(client_id TEXT PRIMARY KEY,name TEXT,secret_hash TEXT,roles TEXT,status TEXT,created_at TEXT);
CREATE TABLE IF NOT EXISTS oauth_token(token_hash TEXT PRIMARY KEY,client_id TEXT,scopes TEXT,expires_at TEXT,created_at TEXT);
CREATE TABLE IF NOT EXISTS ob_consent(consent_id TEXT PRIMARY KEY,client_id TEXT,customer_id INTEGER,access_accounts TEXT,recurring INTEGER,valid_until TEXT,frequency_per_day INTEGER,status TEXT,sca_status TEXT,created_at TEXT,updated_at TEXT);
CREATE TABLE IF NOT EXISTS ob_payment(payment_id TEXT PRIMARY KEY,client_id TEXT,debtor_account_id INTEGER,debtor_iban TEXT,creditor_iban TEXT,creditor_name TEXT,amount_minor INTEGER,fee_minor INTEGER DEFAULT 0,currency TEXT,remittance TEXT,status TEXT,reason_code TEXT,sca_status TEXT,transfer_id INTEGER,idempotency_key TEXT,request_hash TEXT,correlation_id TEXT,created_at TEXT,updated_at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS ob_payment_idem ON ob_payment(client_id,idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS batch_run(batch_run_id INTEGER PRIMARY KEY,business_date TEXT UNIQUE,engine TEXT,status TEXT,month_end INTEGER,accounts_processed INTEGER,interest_total_minor INTEGER,fee_total_minor INTEGER,fee_skipped_count INTEGER,input_extract TEXT,output_postings TEXT,report_text TEXT,correlation_id TEXT,created_at TEXT);
CREATE TABLE IF NOT EXISTS batch_run_item(item_id INTEGER PRIMARY KEY,batch_run_id INTEGER,account_id INTEGER,account_number TEXT,kind TEXT,amount_minor INTEGER,contra_account_id INTEGER,journal_entry_id INTEGER,reason_code TEXT,detail TEXT,UNIQUE(batch_run_id,account_id,kind));
CREATE TABLE IF NOT EXISTS audit_log(audit_id INTEGER PRIMARY KEY,occurred_at TEXT,actor_type TEXT,actor_id TEXT,action TEXT,entity_type TEXT,entity_id TEXT,before_state TEXT,after_state TEXT,correlation_id TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS ob_consent_access(consent_id TEXT,access_date TEXT,access_count INTEGER DEFAULT 0,PRIMARY KEY(consent_id,access_date));
"""
class SqliteRepository:
    adapter_name="sqlite-demo"
    def __init__(self,path=":memory:"):
        # isolation_level=None: autocommit outside an explicit
        # transaction() block, so a lone write is atomic by itself and
        # execute() never silently commits someone else's transaction.
        self.conn=sqlite3.connect(path,check_same_thread=False,isolation_level=None);self.conn.row_factory=sqlite3.Row
        self.lock=threading.RLock();self._txn_depth=0
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.executescript(SCHEMA)
        # Additive migrations for databases created by earlier slices
        # (CREATE TABLE IF NOT EXISTS never adds columns): GBP/FX
        # columns arrive without wiping demo data.
        for table,column,decl in [
                ("account","sort_code","TEXT"),
                ("transfer","fx_mid_rate","TEXT"),
                ("transfer","fx_customer_rate","TEXT"),
                ("transfer","fx_spread_bps","INTEGER"),
                ("transfer","converted_amount_minor","INTEGER"),
                ("transfer","converted_currency","TEXT"),
                ("transfer","spread_minor","INTEGER")]:
            cols=[r[1] for r in self.conn.execute(
                f"PRAGMA table_info({table})")]
            if column not in cols:
                self.conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    @contextmanager
    def transaction(self):
        """One atomic unit of work. The outermost block takes
        BEGIN IMMEDIATE (write lock up front, so a balance check and
        its posting cannot interleave with another writer) and holds
        the repo lock for the whole block; nested blocks join via
        SAVEPOINT so an inner failure rolls back only the inner work
        if the caller catches it. Any exception rolls back."""
        with self.lock:
            depth=self._txn_depth
            if depth==0: self.conn.execute("BEGIN IMMEDIATE")
            else: self.conn.execute(f"SAVEPOINT lilium_sp_{depth}")
            self._txn_depth=depth+1
            try:
                yield self
            except BaseException:
                self._txn_depth=depth
                if depth==0: self.conn.execute("ROLLBACK")
                else:
                    self.conn.execute(f"ROLLBACK TO lilium_sp_{depth}")
                    self.conn.execute(f"RELEASE lilium_sp_{depth}")
                raise
            self._txn_depth=depth
            if depth==0: self.conn.execute("COMMIT")
            else: self.conn.execute(f"RELEASE lilium_sp_{depth}")
    def execute(self,sql,args=()):
        with self.lock:
            return self.conn.execute(sql,args)
    def one(self,sql,args=()):
        with self.lock: return self.conn.execute(sql,args).fetchone()
    def all(self,sql,args=()):
        with self.lock: return self.conn.execute(sql,args).fetchall()
    def reset(self):
        with self.transaction():
            for t in ["batch_run_item","batch_run","ob_payment","ob_consent_access","ob_consent","oauth_token","tpp_client","standing_order_execution","standing_order","posting","journal_entry","transfer","idempotency_key","audit_log","account_holder","account","kyc_check","customer"]:
                self.conn.execute(f"DELETE FROM {t}")


"""Synthetic seed: Lily Luu (they/them), fictional Lilium Bank."""
from .service import now
def seed(svc):
    repo=svc.repo
    if repo.one("SELECT COUNT(*) n FROM customer")["n"]: return
    for num in ["INT-EQUITY","INT-SUSPENSE","INT-FEE-INCOME","INT-SETTLEMENT"]:
        repo.execute("INSERT INTO account(account_number,iban,account_type,currency,status,opened_at) VALUES(?,NULL,'internal','EUR','open',?)",(num,now()))
    actor=("ops","seed");corr="seed-correlation"
    lily=svc.create_customer("Lily Luu","lily.luu@example.invalid",actor,corr)
    svc.kyc_decision(lily["customer_id"],"verified",actor,corr)
    current=svc.open_account(lily["customer_id"],"current",actor,corr)
    savings=svc.open_account(lily["customer_id"],"savings",actor,corr,overdraft_limit_minor=0)
    equity=svc.internal_account("INT-EQUITY")["account_id"]
    svc.post_entry("opening",[(equity,-1250000),(current["account_id"],250000),(savings["account_id"],1000000)],corr,"Opening balances (synthetic seed)")

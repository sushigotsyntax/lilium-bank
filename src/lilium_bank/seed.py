
"""Synthetic seed: Lily Luu (they/them), fictional Lilium Bank."""
from datetime import date
from .open_banking import seed_tpps
from .service import now
def seed(svc):
    repo=svc.repo
    seed_tpps(repo)  # Open Banking TPP registry; idempotent, also post-reset
    # Internal chart of accounts (LIL-FR-12), ensured idempotently so a
    # database seeded by an earlier version gains new internal accounts
    # (INT-INTEREST-EXPENSE arrived with the EOD batch, LIL-FR-31).
    # Per-currency internal accounts (slice 6): FX position/income
    # and GBP equity, so every currency's ledger balances alone.
    for num,ccy in [("INT-EQUITY","EUR"),("INT-SUSPENSE","EUR"),
                    ("INT-FEE-INCOME","EUR"),("INT-SETTLEMENT","EUR"),
                    ("INT-INTEREST-EXPENSE","EUR"),
                    ("INT-EQUITY-GBP","GBP"),
                    ("INT-FX-POSITION-EUR","EUR"),
                    ("INT-FX-POSITION-GBP","GBP"),
                    ("INT-FX-INCOME-EUR","EUR"),
                    ("INT-FX-INCOME-GBP","GBP")]:
        if not repo.one("SELECT account_id FROM account WHERE account_number=?",(num,)):
            repo.execute("INSERT INTO account(account_number,iban,account_type,currency,status,opened_at) VALUES(?,NULL,'internal',?,'open',?)",(num,ccy,now()))
    if repo.one("SELECT COUNT(*) n FROM customer")["n"]: return
    actor=("ops","seed");corr="seed-correlation"
    lily=svc.create_customer("Lily Luu","lily.luu@example.invalid",actor,corr)
    svc.kyc_decision(lily["customer_id"],"verified",actor,corr)
    current=svc.open_account(lily["customer_id"],"current",actor,corr)
    savings=svc.open_account(lily["customer_id"],"savings",actor,corr,overdraft_limit_minor=0)
    gbp=svc.open_account(lily["customer_id"],"current",actor,corr,currency="GBP")
    equity=svc.internal_account("INT-EQUITY")["account_id"]
    svc.post_entry("opening",[(equity,-1250000),(current["account_id"],250000),(savings["account_id"],1000000)],corr,"Opening balances (synthetic seed)")
    equity_gbp=svc.internal_account("INT-EQUITY-GBP")["account_id"]
    svc.post_entry("opening",[(equity_gbp,-120000),(gbp["account_id"],120000)],corr,"Opening GBP balance (synthetic seed)")
    # Slice 3 seed: Lily's rent standing order, first execution due today
    # so "run due" in the demo does something visible immediately.
    svc.create_standing_order(
        lily["customer_id"], current["account_id"], 85000, "monthly",
        date.today().isoformat(), actor, corr,
        creditor_iban="DE44500105175407324931",
        creditor_name="Lilium Lettings",
        remittance="Rent — standing order")

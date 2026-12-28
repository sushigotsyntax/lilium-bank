"""Operations tooling / reconciliation (LIL-FR-13, LIL-FR-27).

Read-only reports for the operations and auditor roles, derived from
the same postings as every other balance (BR-01) - there is no cached
balance to drift, so reconciliation proves the ledger against itself
and against the transfer lifecycle:

- trial balance: total debits = total credits, net zero, plus any
  journal entry whose postings do not sum to zero (impossible via
  the service layer, checked anyway - that is the point of a
  reconciliation report);
- suspense (INT-SUSPENSE) against queued external transfers: every
  queued euro sits in suspense, so the two must agree exactly;
- settlement (INT-SETTLEMENT) against settled external transfers;
- queued-external ageing buckets (0-1, 2-3, 4-7, 8-30, 31+ days
  from creation to the as-of date) with the item list;
- transfers by state, held items (none are produced yet - the held
  state is LIL-FR-17, reported honestly as an empty list);
- exceptions: unbalanced entries, suspense/settlement mismatches,
  stale queued items (>7 days), customer balances below their
  arranged overdraft, closed accounts with a non-zero balance, and
  fee skips from the latest EOD batch.
"""
from datetime import date, datetime

from .standing_orders import parse_date

AGEING_BUCKETS = [(0, 1, "0-1"), (2, 3, "2-3"), (4, 7, "4-7"),
                  (8, 30, "8-30"), (31, None, "31+")]
STALE_QUEUED_DAYS = 7
INTERNAL_ACCOUNTS = ["INT-EQUITY", "INT-SUSPENSE", "INT-SETTLEMENT",
                     "INT-FEE-INCOME", "INT-INTEREST-EXPENSE",
                     "INT-EQUITY-GBP", "INT-FX-POSITION-EUR",
                     "INT-FX-POSITION-GBP", "INT-FX-INCOME-EUR",
                     "INT-FX-INCOME-GBP"]


def ageing_bucket(age_days):
    for low, high, label in AGEING_BUCKETS:
        if age_days >= low and (high is None or age_days <= high):
            return label
    return "31+"


class OpsReports:
    """Mixed into BankService; read-only, uses repo/balance."""

    def _internal_balance(self, number):
        row = self.internal_account(number)
        if row is None:
            return {"account_number": number, "account_id": None,
                    "balance_minor": None, "seeded": False}
        return {"account_number": number,
                "account_id": row["account_id"],
                "currency": row["currency"],
                "balance_minor": self.balance(row["account_id"]),
                "seeded": True}

    def reconciliation_report(self, as_of_value=None):
        from .service import now  # local: service imports this module
        as_of = (parse_date(as_of_value, "as_of") if as_of_value
                 else date.today())

        totals = self.repo.one(
            "SELECT COALESCE(SUM(amount_minor),0) net, "
            "COALESCE(SUM(CASE WHEN amount_minor>0 THEN amount_minor "
            "ELSE 0 END),0) credits, "
            "COALESCE(SUM(CASE WHEN amount_minor<0 THEN -amount_minor "
            "ELSE 0 END),0) debits, COUNT(*) postings FROM posting")
        entries = self.repo.one(
            "SELECT COUNT(*) n FROM journal_entry")["n"]
        # Unbalanced is per entry AND per currency (slice 6): an FX
        # entry nets to a non-zero total across currencies by design,
        # so the check groups by currency.
        unbalanced = [dict(r) for r in self.repo.all(
            "SELECT entry_id, currency, SUM(amount_minor) total_minor, "
            "COUNT(*) posting_count FROM posting "
            "GROUP BY entry_id, currency "
            "HAVING SUM(amount_minor) != 0 ORDER BY entry_id, currency")]
        by_currency = self.trial_balance_by_currency()
        trial_balance = {
            "net_minor": totals["net"],
            "total_credits_minor": totals["credits"],
            "total_debits_minor": totals["debits"],
            "balanced": all(v == 0 for v in by_currency.values())
                        and not unbalanced,
            "by_currency_minor": by_currency,
            "journal_entry_count": entries,
            "posting_count": totals["postings"],
            "unbalanced_journal_entries": unbalanced,
            # No cached balance exists (BR-01/LIL-FR-10), so derived
            # is the only balance; stated rather than implied.
            "cached_balance_note": "No cached balances are stored; "
                                   "every balance is derived from "
                                   "postings, so there is no cache "
                                   "to reconcile against.",
        }

        internal = [self._internal_balance(n) for n in INTERNAL_ACCOUNTS]
        by_number = {i["account_number"]: i for i in internal}

        queued_rows = [dict(r) for r in self.repo.all(
            "SELECT * FROM transfer WHERE transfer_type='external_sepa' "
            "AND state='queued' ORDER BY created_at, transfer_id")]
        queued_items, buckets = [], {
            label: {"bucket": label, "count": 0, "total_minor": 0}
            for _, _, label in AGEING_BUCKETS}
        for t in queued_rows:
            created = datetime.fromisoformat(t["created_at"]).date()
            age = max(0, (as_of - created).days)
            bucket = ageing_bucket(age)
            buckets[bucket]["count"] += 1
            buckets[bucket]["total_minor"] += t["amount_minor"]
            queued_items.append({
                "transfer_id": t["transfer_id"],
                "debtor_account_id": t["debtor_account_id"],
                "creditor_name": t["creditor_name"],
                "creditor_iban": t["creditor_iban"],
                "amount_minor": t["amount_minor"],
                "fee_minor": t["fee_minor"],
                "created_at": t["created_at"],
                "age_days": age,
                "ageing_bucket": bucket,
            })
        queued_total = sum(t["amount_minor"] for t in queued_rows)
        suspense_balance = by_number["INT-SUSPENSE"]["balance_minor"]
        suspense = {
            **by_number["INT-SUSPENSE"],
            "queued_external_count": len(queued_rows),
            "queued_external_total_minor": queued_total,
            "difference_minor": (None if suspense_balance is None
                                 else suspense_balance - queued_total),
            "matches_queued": suspense_balance == queued_total,
        }
        settled_total = self.repo.one(
            "SELECT COALESCE(SUM(amount_minor),0) s FROM transfer "
            "WHERE transfer_type='external_sepa' AND state='settled'"
        )["s"]
        settlement_balance = by_number["INT-SETTLEMENT"]["balance_minor"]
        settlement = {
            **by_number["INT-SETTLEMENT"],
            "settled_external_total_minor": settled_total,
            "difference_minor": (None if settlement_balance is None
                                 else settlement_balance - settled_total),
            "matches_settled": settlement_balance == settled_total,
        }

        by_state = [dict(r) for r in self.repo.all(
            "SELECT state, COUNT(*) count, "
            "COALESCE(SUM(amount_minor),0) total_minor FROM transfer "
            "GROUP BY state ORDER BY state")]
        held = [dict(r) for r in self.repo.all(
            "SELECT transfer_id, amount_minor, created_at FROM transfer "
            "WHERE state='held' ORDER BY transfer_id")]

        exceptions = []
        for entry in unbalanced:
            exceptions.append({
                "type": "unbalanced_journal_entry", "severity": "critical",
                "entry_id": entry["entry_id"],
                "total_minor": entry["total_minor"],
                "detail": "Journal entry postings do not sum to zero."})
        if not suspense["matches_queued"]:
            exceptions.append({
                "type": "suspense_mismatch", "severity": "critical",
                "difference_minor": suspense["difference_minor"],
                "detail": "INT-SUSPENSE balance does not equal the "
                          "total of queued external transfers."})
        if not settlement["matches_settled"]:
            exceptions.append({
                "type": "settlement_mismatch", "severity": "critical",
                "difference_minor": settlement["difference_minor"],
                "detail": "INT-SETTLEMENT balance does not equal the "
                          "total of settled external transfers."})
        for item in queued_items:
            if item["age_days"] > STALE_QUEUED_DAYS:
                exceptions.append({
                    "type": "stale_queued_external", "severity": "warning",
                    "transfer_id": item["transfer_id"],
                    "age_days": item["age_days"],
                    "amount_minor": item["amount_minor"],
                    "detail": f"Queued external transfer is "
                              f"{item['age_days']} days old "
                              f"(> {STALE_QUEUED_DAYS})."})
        for row in self.repo.all(
                "SELECT * FROM account WHERE account_type IN "
                "('current','savings') ORDER BY account_id"):
            balance = self.balance(row["account_id"])
            if balance < -row["overdraft_limit_minor"]:
                exceptions.append({
                    "type": "balance_below_overdraft",
                    "severity": "critical",
                    "account_id": row["account_id"],
                    "account_number": row["account_number"],
                    "balance_minor": balance,
                    "overdraft_limit_minor": row["overdraft_limit_minor"],
                    "detail": "Derived balance is below the arranged "
                              "overdraft limit."})
            if row["status"] == "closed" and balance != 0:
                exceptions.append({
                    "type": "closed_account_nonzero_balance",
                    "severity": "critical",
                    "account_id": row["account_id"],
                    "account_number": row["account_number"],
                    "balance_minor": balance,
                    "detail": "Closed account holds a non-zero "
                              "derived balance."})
        latest_batch = self.eod_batch_latest()
        if latest_batch:
            for exc in latest_batch["exceptions"]:
                exceptions.append({
                    "type": "eod_fee_skipped", "severity": "warning",
                    "business_date": latest_batch["business_date"],
                    "account_id": exc["account_id"],
                    "reason_code": exc["reason_code"],
                    "amount_minor": exc["amount_minor"],
                    "detail": exc["detail"]})

        return {
            "report": "reconciliation",
            "screen": "SCR-OPS-01",
            "as_of": as_of.isoformat(),
            "generated_at": now(),
            "currencies": sorted(by_currency),
            "healthy": not exceptions and trial_balance["balanced"],
            "trial_balance": trial_balance,
            "internal_accounts": internal,
            "suspense": suspense,
            "settlement": settlement,
            "queued_external_ageing": {
                "buckets": [buckets[label]
                            for _, _, label in AGEING_BUCKETS],
                "items": queued_items,
            },
            "transfers_by_state": by_state,
            "held_transfers": held,
            "exceptions": exceptions,
            "last_eod_batch": (
                {k: latest_batch[k] for k in (
                    "batch_run_id", "business_date", "status", "engine",
                    "engine_label", "month_end",
                    "accounts_processed", "interest_total_minor",
                    "fee_total_minor", "fee_skipped_count",
                    "postings_imported", "created_at")}
                if latest_batch else None),
        }

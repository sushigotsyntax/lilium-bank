"""Standing orders (slice 3, LIL-FR-23): schedule maths + execution engine.

Retry policy (explicit configuration, requirements LIL-FR-23): an execution
that fails for insufficient funds (AM04) is retried on the next business day,
up to RETRY_LIMIT retries (so RETRY_LIMIT + 1 attempts in total). If it still
fails, that period is recorded as skipped and the schedule moves on to the
next period — it never silently retries forever and never double-pays: the
transfer for a period is created under the idempotency key
``so-<id>-<scheduled-date>``, so re-running the batch replays the original
transfer instead of posting again. Business days are Monday–Friday; there is
no holiday calendar in the demo (honest scope).

Each execution is a normal transfer through the ledger (internal settles
immediately; external queues with the visible EUR 0.50 fee posting).
"""
import calendar
from datetime import date, timedelta

from .errors import BankError
from .iban import valid_iban

RETRY_LIMIT = 2  # retries after the first attempt, next business day each
FREQUENCIES = ("weekly", "monthly")


def parse_date(value, field="date"):
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        raise BankError("VALIDATION_FAILED",
                        f"{field} must look like 2026-12-28.", 400)


def next_occurrence(scheduled, frequency, anchor_day=None):
    """Next scheduled date after ``scheduled``.

    Monthly orders keep their anchor day with month-end clamping:
    31 Jan -> 28 Feb (29 in a leap year) -> 31 Mar, not 28 Mar.
    """
    if frequency == "weekly":
        return scheduled + timedelta(days=7)
    if frequency == "monthly":
        anchor = anchor_day or scheduled.day
        year = scheduled.year + (1 if scheduled.month == 12 else 0)
        month = 1 if scheduled.month == 12 else scheduled.month + 1
        day = min(anchor, calendar.monthrange(year, month)[1])
        return date(year, month, day)
    raise BankError("VALIDATION_FAILED",
                    "Frequency must be weekly or monthly.", 400)


def next_business_day(day):
    """Next Mon–Fri day after ``day`` (no holiday calendar — demo scope)."""
    nxt = day + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


class StandingOrders:
    """Mixed into BankService; uses its repo/audit/transfer methods."""

    # ---- helpers -------------------------------------------------------
    def _so_row(self, so_id):
        r = self.repo.one(
            "SELECT * FROM standing_order WHERE standing_order_id=?",
            (so_id,))
        if not r:
            raise BankError("NOT_FOUND", "Standing order not found.", 404)
        return dict(r)

    def standing_order(self, so_id):
        d = self._so_row(so_id)
        d["amount"] = {"amount_minor": d["amount_minor"],
                       "currency": d["currency"]}
        d["retry_policy"] = {
            "retry_limit": RETRY_LIMIT,
            "retry_on": "next business day (Mon-Fri, no holiday calendar)",
            "after_retries": "period recorded as skipped; schedule moves on",
        }
        return d

    def standing_orders_for(self, customer_id=None):
        if customer_id is None:
            rows = self.repo.all(
                "SELECT standing_order_id FROM standing_order "
                "ORDER BY standing_order_id")
        else:
            rows = self.repo.all(
                "SELECT standing_order_id FROM standing_order "
                "WHERE customer_id=? ORDER BY standing_order_id",
                (customer_id,))
        return [self.standing_order(r["standing_order_id"]) for r in rows]

    def standing_order_executions(self, so_id=None, limit=50):
        if so_id is None:
            rows = self.repo.all(
                "SELECT * FROM standing_order_execution "
                "ORDER BY execution_id DESC LIMIT ?", (limit,))
        else:
            rows = self.repo.all(
                "SELECT * FROM standing_order_execution "
                "WHERE standing_order_id=? ORDER BY execution_id DESC "
                "LIMIT ?", (so_id, limit))
        return [dict(r) for r in rows]

    def _validate_so(self, debtor_id, creditor_id, creditor_iban,
                     creditor_name, amount_minor, frequency,
                     start, end):
        if frequency not in FREQUENCIES:
            raise BankError("VALIDATION_FAILED",
                            "Frequency must be weekly or monthly.", 400)
        if isinstance(amount_minor, bool) or not isinstance(amount_minor, int) or amount_minor <= 0:
            raise BankError("VALIDATION_FAILED",
                            "Amount must be positive minor units.", 400)
        if end is not None and end < start:
            raise BankError("VALIDATION_FAILED",
                            "End date must not be before start date.", 400)
        debtor = self.account(debtor_id)
        if creditor_id is not None:
            if creditor_id == debtor_id:
                raise BankError("VALIDATION_FAILED",
                                "Debtor and creditor accounts differ.", 400)
            creditor = self.account(creditor_id)
            if creditor["currency"] != debtor["currency"]:
                raise BankError(
                    "CURRENCY_MISMATCH",
                    "Standing orders are same-currency only "
                    f"({debtor['currency']} -> {creditor['currency']} "
                    "would need an FX conversion each period, which "
                    "standing orders do not do).", 422)
        else:
            if debtor["currency"] != "EUR":
                raise BankError(
                    "CURRENCY_NOT_SUPPORTED",
                    "External standing orders are EUR SEPA-style only; "
                    "GBP sort-code payments are not supported yet.",
                    422)
            if not creditor_name:
                raise BankError("VALIDATION_FAILED",
                                "creditor_name is required for an external "
                                "standing order.", 400)
            if not valid_iban(creditor_iban or ""):
                raise BankError("INVALID_IBAN",
                                "Creditor IBAN failed mod-97 validation.",
                                422, reason_code="AC01")

    # ---- create / amend / cancel --------------------------------------
    def create_standing_order(self, customer_id, debtor_id, amount_minor,
                              frequency, start_date, actor, corr,
                              creditor_id=None, creditor_iban=None,
                              creditor_name=None, remittance="",
                              end_date=None):
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date") if end_date else None
        self._validate_so(debtor_id, creditor_id, creditor_iban,
                          creditor_name, amount_minor, frequency, start, end)
        so_currency = self.account(debtor_id)["currency"]
        # Service-layer ownership, as for transfers: a customer actor
        # creates orders only for themselves, debiting their own account.
        self._check_debtor_owner(actor, debtor_id)
        if actor[0] == "customer" and str(actor[1]) != str(customer_id):
            raise BankError("FORBIDDEN",
                            "Customers can only create standing orders "
                            "for themselves.", 403)
        from .service import now
        with self.repo.transaction():
            cur = self.repo.execute(
                "INSERT INTO standing_order(customer_id,debtor_account_id,"
                "creditor_account_id,creditor_iban,creditor_name,amount_minor,"
                "currency,remittance_information,frequency,anchor_day,"
                "start_date,end_date,next_scheduled_date,next_attempt_date,"
                "attempts_for_period,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,'active',?,?)",
                (customer_id, debtor_id, creditor_id,
                 "".join(str(creditor_iban).split()).upper() if creditor_iban else None,
                 creditor_name, amount_minor, so_currency, remittance, frequency, start.day,
                 start.isoformat(), end.isoformat() if end else None,
                 start.isoformat(), start.isoformat(), now(), now()))
            so_id = cur.lastrowid
            self.audit(actor, "standing_order.created", "standing_order",
                       so_id, None, "active", corr,
                       {"amount_minor": amount_minor, "frequency": frequency,
                        "start_date": start.isoformat()})
            return self.standing_order(so_id)

    def _check_so_owner(self, so, actor):
        if actor and actor[0] == "customer" \
                and str(actor[1]) != str(so["customer_id"]):
            raise BankError("NOT_FOUND", "Standing order not found.", 404)

    def amend_standing_order(self, so_id, actor, corr, amount_minor=None,
                             creditor_id=None, creditor_iban=None,
                             creditor_name=None, remittance=None,
                             frequency=None, end_date=None,
                             clear_end_date=False):
        so = self._so_row(so_id)
        self._check_so_owner(so, actor)
        if so["status"] != "active":
            raise BankError("STANDING_ORDER_STATE_CONFLICT",
                            "Only active standing orders can be amended.",
                            409)
        new_amount = (so["amount_minor"] if amount_minor is None
                      else amount_minor)
        new_freq = frequency or so["frequency"]
        # Creditor: supplying either shape replaces the other.
        if creditor_id is not None:
            new_creditor_id, new_iban, new_name = creditor_id, None, None
        elif creditor_iban is not None or creditor_name is not None:
            new_creditor_id = None
            new_iban = creditor_iban or so["creditor_iban"]
            new_name = creditor_name or so["creditor_name"]
        else:
            new_creditor_id = so["creditor_account_id"]
            new_iban, new_name = so["creditor_iban"], so["creditor_name"]
        start = parse_date(so["start_date"])
        if clear_end_date:
            new_end = None
        elif end_date is not None:
            new_end = parse_date(end_date, "end_date")
        else:
            new_end = parse_date(so["end_date"]) if so["end_date"] else None
        self._validate_so(so["debtor_account_id"], new_creditor_id, new_iban,
                          new_name, new_amount, new_freq, start, new_end)
        from .service import now
        with self.repo.transaction():
            self.repo.execute(
                "UPDATE standing_order SET creditor_account_id=?,"
                "creditor_iban=?,creditor_name=?,amount_minor=?,"
                "remittance_information=?,frequency=?,end_date=?,updated_at=? "
                "WHERE standing_order_id=?",
                (new_creditor_id,
                 "".join(str(new_iban).split()).upper() if new_iban else None,
                 new_name, new_amount,
                 so["remittance_information"] if remittance is None else remittance,
                 new_freq, new_end.isoformat() if new_end else None, now(),
                 so_id))
            self.audit(actor, "standing_order.amended", "standing_order", so_id,
                       "active", "active", corr,
                       {"amount_minor": new_amount, "frequency": new_freq})
            return self.standing_order(so_id)

    def cancel_standing_order(self, so_id, actor, corr):
        so = self._so_row(so_id)
        self._check_so_owner(so, actor)
        if so["status"] == "cancelled":
            return self.standing_order(so_id)  # cancelling twice is a no-op
        from .service import now
        with self.repo.transaction():
            self.repo.execute(
                "UPDATE standing_order SET status='cancelled',cancelled_at=?,"
                "updated_at=? WHERE standing_order_id=?",
                (now(), now(), so_id))
            self.audit(actor, "standing_order.cancelled", "standing_order",
                       so_id, so["status"], "cancelled", corr)
            return self.standing_order(so_id)

    # ---- execution engine ---------------------------------------------
    def _record_execution(self, so_id, scheduled, attempt_date, attempt_no,
                          status, reason_code=None, detail=None,
                          transfer_id=None):
        from .service import now
        cur = self.repo.execute(
            "INSERT INTO standing_order_execution(standing_order_id,"
            "scheduled_date,attempt_date,attempt_no,status,reason_code,"
            "detail,transfer_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (so_id, scheduled.isoformat(), attempt_date.isoformat(),
             attempt_no, status, reason_code, detail, transfer_id, now()))
        return cur.lastrowid

    def _advance_period(self, so, scheduled):
        """Move to the next period, or complete if past the end date."""
        from .service import now
        nxt = next_occurrence(scheduled, so["frequency"], so["anchor_day"])
        end = parse_date(so["end_date"]) if so["end_date"] else None
        if end is not None and nxt > end:
            self.repo.execute(
                "UPDATE standing_order SET status='completed',"
                "next_scheduled_date=?,next_attempt_date=?,"
                "attempts_for_period=0,updated_at=? "
                "WHERE standing_order_id=?",
                (nxt.isoformat(), nxt.isoformat(), now(),
                 so["standing_order_id"]))
        else:
            self.repo.execute(
                "UPDATE standing_order SET next_scheduled_date=?,"
                "next_attempt_date=?,attempts_for_period=0,updated_at=? "
                "WHERE standing_order_id=?",
                (nxt.isoformat(), nxt.isoformat(), now(),
                 so["standing_order_id"]))

    def run_due_standing_orders(self, business_date, actor, corr):
        """Batch: execute everything due on/before ``business_date``.

        Catch-up is sequential per period, so advancing the demo clock by
        a month executes each missed period in order. Returns a summary
        with one entry per attempt made in this run.

        Batch action: ``actor`` must be ("ops", ...) or
        ("system", ...) -- enforced here in the service layer so the
        REST route, the web action and any wrapper/scheduler share
        one check. A customer actor is 403 FORBIDDEN (anonymous 401)
        and nothing executes. Individual executions still post under
        the ("system", "standing-orders") mandate below.
        """
        from .service import require_ops_or_system_actor
        require_ops_or_system_actor(actor)
        biz = parse_date(business_date, "business_date")
        results = []
        due_ids = [r["standing_order_id"] for r in self.repo.all(
            "SELECT standing_order_id FROM standing_order "
            "WHERE status='active' AND next_attempt_date<=? "
            "ORDER BY standing_order_id", (biz.isoformat(),))]
        for so_id in due_ids:
            # Loop: one order may have several periods (or retries) due.
            while True:
                so = self._so_row(so_id)
                if so["status"] != "active":
                    break
                scheduled = parse_date(so["next_scheduled_date"])
                attempt_date = parse_date(so["next_attempt_date"])
                end = parse_date(so["end_date"]) if so["end_date"] else None
                if end is not None and scheduled > end:
                    from .service import now
                    self.repo.execute(
                        "UPDATE standing_order SET status='completed',"
                        "updated_at=? WHERE standing_order_id=?",
                        (now(), so_id))
                    break
                if attempt_date > biz:
                    break
                attempt_no = so["attempts_for_period"] + 1
                key = f"so-{so_id}-{scheduled.isoformat()}"
                remittance = (so["remittance_information"] or
                              "Standing order")
                try:
                    if so["creditor_account_id"] is not None:
                        transfer, replayed = self.internal_transfer(
                            so["debtor_account_id"],
                            so["creditor_account_id"], so["amount_minor"],
                            remittance, ("system", "standing-orders"),
                            key, corr)
                    else:
                        transfer, replayed = self.external_transfer(
                            so["debtor_account_id"], so["creditor_iban"],
                            so["creditor_name"], so["amount_minor"],
                            remittance, ("system", "standing-orders"),
                            key, corr)
                except BankError as exc:
                    self._record_execution(
                        so_id, scheduled, attempt_date, attempt_no,
                        "failed", exc.reason_code or exc.code, exc.message)
                    self.audit(
                        actor, "standing_order.execution_failed",
                        "standing_order", so_id, "active", "active", corr,
                        {"scheduled_date": scheduled.isoformat(),
                         "attempt": attempt_no,
                         "reason_code": exc.reason_code or exc.code})
                    results.append({
                        "standing_order_id": so_id,
                        "scheduled_date": scheduled.isoformat(),
                        "attempt_date": attempt_date.isoformat(),
                        "attempt_no": attempt_no, "status": "failed",
                        "reason_code": exc.reason_code or exc.code,
                        "detail": exc.message})
                    retryable = exc.code == "INSUFFICIENT_FUNDS"
                    if retryable and attempt_no <= RETRY_LIMIT:
                        from .service import now
                        retry_on = next_business_day(attempt_date)
                        self.repo.execute(
                            "UPDATE standing_order SET "
                            "next_attempt_date=?,attempts_for_period=?,"
                            "updated_at=? WHERE standing_order_id=?",
                            (retry_on.isoformat(), attempt_no, now(), so_id))
                        continue  # retry may itself be due in this run
                    # Retries exhausted (or not retryable): skip period.
                    self._record_execution(
                        so_id, scheduled, attempt_date, attempt_no,
                        "skipped", exc.reason_code or exc.code,
                        "Retry policy exhausted; period skipped."
                        if retryable else
                        "Not retryable; period skipped.")
                    results.append({
                        "standing_order_id": so_id,
                        "scheduled_date": scheduled.isoformat(),
                        "attempt_date": attempt_date.isoformat(),
                        "attempt_no": attempt_no, "status": "skipped",
                        "reason_code": exc.reason_code or exc.code})
                    self._advance_period(so, scheduled)
                    continue
                # Success (or idempotent replay of an earlier success).
                already = self.repo.one(
                    "SELECT execution_id FROM standing_order_execution "
                    "WHERE standing_order_id=? AND scheduled_date=? "
                    "AND status='executed'",
                    (so_id, scheduled.isoformat()))
                if not already:
                    self._record_execution(
                        so_id, scheduled, attempt_date, attempt_no,
                        "executed", None,
                        "Idempotent replay; original transfer returned."
                        if replayed else None,
                        transfer["transfer_id"])
                self.audit(
                    actor, "standing_order.executed", "standing_order",
                    so_id, "active", "active", corr,
                    {"scheduled_date": scheduled.isoformat(),
                     "transfer_id": transfer["transfer_id"],
                     "amount_minor": so["amount_minor"],
                     "replayed": replayed})
                results.append({
                    "standing_order_id": so_id,
                    "scheduled_date": scheduled.isoformat(),
                    "attempt_date": attempt_date.isoformat(),
                    "attempt_no": attempt_no, "status": "executed",
                    "transfer_id": transfer["transfer_id"],
                    "transfer_state": transfer["state"],
                    "fee_minor": transfer["fee_minor"],
                    "replayed": replayed})
                self._advance_period(so, scheduled)
        summary = {
            "business_date": biz.isoformat(),
            "attempts": results,
            "executed": sum(1 for r in results
                            if r["status"] == "executed"),
            "failed": sum(1 for r in results if r["status"] == "failed"),
            "skipped": sum(1 for r in results if r["status"] == "skipped"),
            "retry_policy": {
                "retry_limit": RETRY_LIMIT,
                "retry_on": "next business day (Mon-Fri)",
                "after_retries": "period skipped, schedule moves on",
            },
        }
        self.audit(actor, "standing_order.batch_run", "standing_order",
                   "batch", None, None, corr,
                   {"business_date": biz.isoformat(),
                    "executed": summary["executed"],
                    "failed": summary["failed"],
                    "skipped": summary["skipped"]})
        return summary

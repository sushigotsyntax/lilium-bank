"""End-of-day batch (LIL-FR-31): COBOL program + file contract.

The batch is deliberately legacy-shaped. The Python core writes a
fixed-width extract (accounts, derived balances, rate, fee, business
date), the COBOL program ``cobol/lileod01.cbl`` computes the day's
postings and a trial-balance report, and the Python core imports the
postings file as balanced journal entries. The COBOL program never
touches the database; the file contract (cobol/README.md,
docs/eod-batch.md) is the integration seam.

Honest engine labelling, everywhere it surfaces: when a GnuCOBOL
compiler (``cobc``) and the COBOL source are available the batch
compiles and runs the real program and says so
(``engine="cobol-gnucobol"``, ``cobol_executed=True``). When they are
not - or ``LILIUM_EOD_ENGINE=simulate`` forces it - a Python
simulation of the same file contract produces byte-identical
postings and a same-shaped report whose ENGINE line states plainly
that COBOL was NOT executed (``engine="python-simulation"``,
``cobol_executed=False``). ``LILIUM_EOD_ENGINE=cobol`` refuses to
simulate and errors instead. COBOL execution is never faked.

Business rules (identical in COBOL and simulation):
- Interest: savings accounts (open or frozen) with a positive
  derived balance earn one day at SAVINGS_RATE_BPS (2.50% p.a.),
  ACT/365: ``balance * bps / 10000 / 365``, Decimal half-up to
  whole minor units. Sub-cent results round to zero and post
  nothing; no fractional accrual is carried forward (documented
  simplification - a real core accrues in a sub-ledger).
  Contra: INT-INTEREST-EXPENSE.
- Monthly fee: MONTHLY_FEE_MINOR (EUR 2.50) on current accounts,
  only when the business date is the last calendar day of its
  month. Frozen accounts are skipped (reason FROZEN); accounts
  whose balance + arranged overdraft is below the fee are skipped
  in full (reason AM04) - never partial, never fee-driven negative
  beyond the arranged limit. Contra: INT-FEE-INCOME. If EOD is not
  run on month-end, that month's fee is simply not charged
  (documented; re-running an earlier date cannot back-charge).
- Idempotency: one batch run per business date, keyed
  ``eod-<YYYY-MM-DD>`` and enforced by a UNIQUE constraint.
  Re-running a completed date returns the stored run with
  ``replayed=True`` and posts nothing.
"""
import calendar
import os
import shutil
import subprocess
import tempfile
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from .errors import BankError
from .standing_orders import parse_date

SAVINGS_RATE_BPS = 250        # 2.50% per annum, ACT/365 daily accrual
MONTHLY_FEE_MINOR = 250       # EUR 2.50, current accounts, month-end
RECORD_LEN = 80
COBOL_PROGRAM = "lileod01.cbl"

ENGINE_COBOL = "cobol-gnucobol"
ENGINE_SIMULATION = "python-simulation"
SIMULATION_LABEL = (
    "Python simulation of the COBOL file contract - "
    "COBOL was NOT executed (cobc unavailable or simulation forced)")
COBOL_LABEL = "GnuCOBOL program LILEOD01 (compiled and executed)"


def interest_minor(balance_minor, rate_bps=SAVINGS_RATE_BPS):
    """One day of ACT/365 interest, half-up to whole minor units."""
    if balance_minor <= 0:
        return 0
    exact = (Decimal(balance_minor) * Decimal(rate_bps)
             / Decimal(10_000) / Decimal(365))
    return int(exact.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def is_month_end(day):
    return day.day == calendar.monthrange(day.year, day.month)[1]


# ---- fixed-width file contract -------------------------------------------
# Layouts are byte-for-byte the COBOL record definitions in
# cobol/lileod01.cbl; cobol/README.md is the readable contract.

def _signed(value, digits):
    return ("-" if value < 0 else "+") + str(abs(value)).rjust(digits, "0")


def build_extract(business_date, accounts, interest_expense_id,
                  fee_income_id, rate_bps=SAVINGS_RATE_BPS,
                  fee_minor=MONTHLY_FEE_MINOR):
    """accounts: dicts with account_id/account_number/account_type/
    status/balance_minor/overdraft_limit_minor (current+savings,
    open/frozen only - the caller filters). Returns extract text."""
    lines = [
        "H" + business_date.strftime("%Y%m%d")
        + str(rate_bps).rjust(5, "0")
        + str(fee_minor).rjust(9, "0")
        + ("Y" if is_month_end(business_date) else "N")
        + str(interest_expense_id).rjust(10, "0")
        + str(fee_income_id).rjust(10, "0")
    ]
    total = 0
    for a in accounts:
        total += a["balance_minor"]
        lines.append(
            "A" + str(a["account_id"]).rjust(10, "0")
            + ("S" if a["account_type"] == "savings" else "C")
            + ("F" if a["status"] == "frozen" else "O")
            + _signed(a["balance_minor"], 12)
            + str(a["overdraft_limit_minor"]).rjust(12, "0")
            + str(a["account_number"])[:16].ljust(16))
    lines.append("T" + str(len(accounts)).rjust(10, "0")
                 + _signed(total, 12))
    return "\n".join(line.ljust(RECORD_LEN) for line in lines) + "\n"


def _amt_disp(amount):
    """Mirror the COBOL edited picture ZZZ,ZZZ,ZZZ,ZZ9 (15 chars)."""
    return f"{amount:15,}"


def simulate_eod(extract_text):
    """Python simulation of LILEOD01 over the same file contract.

    Returns (postings_text, report_text). Postings are byte-identical
    to the COBOL program's; the report differs only in its ENGINE
    line, which states that COBOL was not executed.
    """
    lines = [ln.ljust(RECORD_LEN) for ln in extract_text.splitlines()
             if ln.strip()]
    if not lines or lines[0][0] != "H":
        raise BankError("BATCH_INPUT_INVALID",
                        "EOD extract is missing its H header record.", 500)
    header = lines[0]
    biz = header[1:9]
    rate_bps = int(header[9:14])
    fee_minor = int(header[14:23])
    month_end = header[23] == "Y"
    int_exp_acct = int(header[24:34])
    fee_inc_acct = int(header[34:44])

    out, report = [], [
        "LILIUM BANK - END OF DAY BATCH REPORT (LILEOD01)",
        "ENGINE: PYTHON-SIMULATION (COBOL NOT EXECUTED - "
        "cobc unavailable or simulation forced)",
        f"BUSINESS DATE: {biz}  MONTH-END: "
        f"{'Y' if month_end else 'N'}  SAVINGS RATE BPS: "
        f"{rate_bps:05d}  MONTHLY FEE MINOR: {fee_minor:09d}",
        "---",
    ]
    count = balance_sum = 0
    int_count = int_total = fee_count = fee_total = skip_count = 0
    trailer = None
    for line in lines[1:]:
        kind = line[0]
        if kind == "T":
            trailer = (int(line[1:11]),
                       int(line[12:24]) * (-1 if line[11] == "-" else 1))
            continue
        if kind != "A":
            raise BankError("BATCH_INPUT_INVALID",
                            f"Unknown EOD extract record type {kind!r}.",
                            500)
        count += 1
        acct_id = int(line[1:11])
        acct_type, status = line[11], line[12]
        balance = int(line[14:26]) * (-1 if line[13] == "-" else 1)
        overdraft = int(line[26:38])
        acct_number = line[38:54]
        balance_sum += balance
        if acct_type == "S":
            interest = interest_minor(balance, rate_bps)
            if interest > 0:
                out.append(
                    "P" + biz + str(acct_id).rjust(10, "0")
                    + str(int_exp_acct).rjust(10, "0") + "I"
                    + str(interest).rjust(12, "0") + acct_number)
                int_count += 1
                int_total += interest
                report.append(
                    f"INTEREST ACCT {acct_id:010d} AMOUNT-MINOR "
                    f"{_amt_disp(interest)}")
        elif acct_type == "C" and month_end:
            reason = None
            if status == "F":
                reason = "FROZEN"
            elif balance + overdraft < fee_minor:
                reason = "AM04"
            if reason:
                out.append(
                    "X" + biz + str(acct_id).rjust(10, "0") + "F"
                    + reason.ljust(8) + str(fee_minor).rjust(12, "0")
                    + acct_number)
                skip_count += 1
                report.append(
                    f"FEE-SKIP ACCT {acct_id:010d} REASON "
                    f"{reason.ljust(8)} AMOUNT-MINOR "
                    f"{_amt_disp(fee_minor)}")
            else:
                out.append(
                    "P" + biz + str(acct_id).rjust(10, "0")
                    + str(fee_inc_acct).rjust(10, "0") + "F"
                    + str(fee_minor).rjust(12, "0") + acct_number)
                fee_count += 1
                fee_total += fee_minor
                report.append(
                    f"FEE      ACCT {acct_id:010d} AMOUNT-MINOR "
                    f"{_amt_disp(fee_minor)}")
    trailer_ok = trailer == (count, balance_sum)
    out.append("T" + str(len(out)).rjust(10, "0")
               + str(int_total).rjust(12, "0")
               + str(fee_total).rjust(12, "0")
               + str(skip_count).rjust(10, "0"))
    report += [
        "---",
        f"ACCOUNTS PROCESSED: {count:010d}",
        f"INTEREST POSTINGS: {int_count:010d} TOTAL-MINOR "
        f"{_amt_disp(int_total)}",
        f"FEE POSTINGS: {fee_count:010d} TOTAL-MINOR "
        f"{_amt_disp(fee_total)}",
        f"FEE SKIPPED: {skip_count:010d}",
        "TRIAL BALANCE CHECK: EVERY POSTING IS A BALANCED PAIR",
        f"  INTEREST CREDITS = EXPENSE DEBITS = {int_total:012d} "
        f"MINOR; FEE DEBITS = INCOME CREDITS = {fee_total:012d} "
        "MINOR; NET 0",
        "INPUT TRAILER CHECK: OK" if trailer_ok else
        "INPUT TRAILER CHECK: MISMATCH - DO NOT IMPORT",
        "END OF REPORT",
    ]
    if not trailer_ok:
        raise BankError("BATCH_INPUT_INVALID",
                        "EOD extract trailer does not match its "
                        "account records; refusing to import.", 500)
    postings = "\n".join(ln.ljust(RECORD_LEN) for ln in out) + "\n"
    return postings, "\n".join(report) + "\n"


def parse_postings(postings_text, business_date):
    """Validate an output postings file (either engine) before import.

    Returns (items, exceptions, totals). Every record is checked
    against the contract: date, kind, positive amount, trailer
    counts/totals. Anything off-spec refuses the whole file -
    a batch file is imported whole or not at all.
    """
    biz = business_date.strftime("%Y%m%d")
    items, exceptions = [], []
    trailer = None
    for raw in postings_text.splitlines():
        if not raw.strip():
            continue
        line = raw.ljust(RECORD_LEN)
        kind = line[0]
        if kind == "P":
            if line[1:9] != biz:
                raise BankError("BATCH_OUTPUT_INVALID",
                                "Posting record date does not match "
                                "the business date.", 500)
            amount = int(line[30:42])
            if amount <= 0 or line[29] not in ("I", "F"):
                raise BankError("BATCH_OUTPUT_INVALID",
                                "Posting record has a bad kind or "
                                "non-positive amount.", 500)
            items.append({
                "account_id": int(line[9:19]),
                "contra_account_id": int(line[19:29]),
                "kind": "interest" if line[29] == "I" else "fee",
                "amount_minor": amount,
                "account_number": line[42:58].strip(),
            })
        elif kind == "X":
            exceptions.append({
                "account_id": int(line[9:19]),
                "kind": "fee_skipped",
                "reason_code": line[20:28].strip(),
                "amount_minor": int(line[28:40]),
                "account_number": line[40:56].strip(),
            })
        elif kind == "T":
            trailer = {"count": int(line[1:11]),
                       "interest_total_minor": int(line[11:23]),
                       "fee_total_minor": int(line[23:35]),
                       "fee_skipped_count": int(line[35:45])}
        else:
            raise BankError("BATCH_OUTPUT_INVALID",
                            f"Unknown postings record type {kind!r}.",
                            500)
    totals = {
        "interest_total_minor": sum(i["amount_minor"] for i in items
                                    if i["kind"] == "interest"),
        "fee_total_minor": sum(i["amount_minor"] for i in items
                               if i["kind"] == "fee"),
        "fee_skipped_count": len(exceptions),
    }
    if trailer is None or trailer["count"] != len(items) + len(exceptions) \
            or any(trailer[k] != totals[k] for k in totals):
        raise BankError("BATCH_OUTPUT_INVALID",
                        "Postings trailer does not match its records; "
                        "refusing to import.", 500)
    return items, exceptions, totals


def cobol_source_path():
    """Locate cobol/lileod01.cbl: env override, repo layout, cwd."""
    env = os.environ.get("LILIUM_COBOL_SOURCE")
    candidates = [env] if env else []
    here = os.path.dirname(os.path.abspath(__file__))
    candidates += [
        os.path.join(here, "..", "..", "cobol", COBOL_PROGRAM),
        os.path.join(os.getcwd(), "cobol", COBOL_PROGRAM),
        os.path.join("/app", "cobol", COBOL_PROGRAM),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return os.path.abspath(cand)
    return None


def run_cobol(extract_text, cobc=None, source=None):
    """Compile and run the real COBOL program. Never simulated here:
    any failure is an error, not a silent fallback."""
    cobc = cobc or shutil.which("cobc")
    source = source or cobol_source_path()
    if not cobc or not source:
        raise BankError("BATCH_ENGINE_UNAVAILABLE",
                        "GnuCOBOL (cobc) and/or cobol/lileod01.cbl "
                        "not available.", 503)
    with tempfile.TemporaryDirectory(prefix="lilium-eod-") as work:
        paths = {name: os.path.join(work, name) for name in
                 ("eod-input.dat", "eod-postings.dat", "eod-report.txt")}
        with open(paths["eod-input.dat"], "w", encoding="utf-8") as fh:
            fh.write(extract_text)
        exe = os.path.join(work, "lileod01")
        build = subprocess.run([cobc, "-x", "-o", exe, source],
                               capture_output=True, text=True, timeout=120)
        if build.returncode != 0:
            raise BankError("BATCH_ENGINE_FAILED",
                            "cobc failed to compile LILEOD01: "
                            + (build.stderr or build.stdout)[:500], 500)
        env = dict(os.environ,
                   LILIUM_EOD_INPUT=paths["eod-input.dat"],
                   LILIUM_EOD_POSTINGS=paths["eod-postings.dat"],
                   LILIUM_EOD_REPORT=paths["eod-report.txt"])
        run = subprocess.run([exe], capture_output=True, text=True,
                             timeout=60, env=env, cwd=work)
        report = ""
        if os.path.isfile(paths["eod-report.txt"]):
            with open(paths["eod-report.txt"], encoding="utf-8") as fh:
                report = fh.read()
        if run.returncode != 0:
            raise BankError("BATCH_ENGINE_FAILED",
                            f"LILEOD01 exited {run.returncode}; "
                            "postings not imported. "
                            + (run.stdout or "")[:300], 500)
        with open(paths["eod-postings.dat"], encoding="utf-8") as fh:
            postings = fh.read()
    return postings, report


def run_engine(extract_text):
    """Pick the engine honestly. Returns (postings, report, engine)."""
    mode = os.environ.get("LILIUM_EOD_ENGINE", "auto").lower()
    if mode == "cobol":
        postings, report = run_cobol(extract_text)
        return postings, report, ENGINE_COBOL
    if mode == "simulate":
        postings, report = simulate_eod(extract_text)
        return postings, report, ENGINE_SIMULATION
    if shutil.which("cobc") and cobol_source_path():
        postings, report = run_cobol(extract_text)
        return postings, report, ENGINE_COBOL
    postings, report = simulate_eod(extract_text)
    return postings, report, ENGINE_SIMULATION


class EodBatch:
    """Mixed into BankService; uses repo/balance/post_entry/audit."""

    def _batch_accounts(self):
        rows = self.repo.all(
            "SELECT * FROM account WHERE account_type IN "
            "('current','savings') AND status IN ('open','frozen') "
            "ORDER BY account_id")
        return [{**dict(r), "balance_minor": self.balance(r["account_id"])}
                for r in rows]

    def _batch_run_dict(self, row, replayed=False):
        items = [dict(r) for r in self.repo.all(
            "SELECT * FROM batch_run_item WHERE batch_run_id=? "
            "ORDER BY item_id", (row["batch_run_id"],))]
        posted = [i for i in items if i["kind"] in ("interest", "fee")]
        skipped = [i for i in items if i["kind"] == "fee_skipped"]
        engine = row["engine"]
        return {
            "batch_run_id": row["batch_run_id"],
            "business_date": row["business_date"],
            "idempotency_key": f"eod-{row['business_date']}",
            "status": row["status"],
            "replayed": replayed,
            "engine": engine,
            "engine_label": (COBOL_LABEL if engine == ENGINE_COBOL
                             else SIMULATION_LABEL),
            "cobol_executed": engine == ENGINE_COBOL,
            "month_end": bool(row["month_end"]),
            "interest_rate_bps": SAVINGS_RATE_BPS,
            "interest_rate_percent": "2.50",
            "interest_basis": "ACT/365 daily accrual, half-up to "
                              "minor units",
            "monthly_fee_minor": MONTHLY_FEE_MINOR,
            "accounts_processed": row["accounts_processed"],
            "interest_posting_count": sum(
                1 for i in posted if i["kind"] == "interest"),
            "interest_total_minor": row["interest_total_minor"],
            "fee_posting_count": sum(
                1 for i in posted if i["kind"] == "fee"),
            "fee_total_minor": row["fee_total_minor"],
            "fee_skipped_count": row["fee_skipped_count"],
            "postings_imported": len(posted),
            "items": posted,
            "exceptions": skipped,
            "input_extract": row["input_extract"],
            "output_postings": row["output_postings"],
            "report_text": row["report_text"],
            "trial_balance_minor": self.trial_balance(),
            "correlation_id": row["correlation_id"],
            "created_at": row["created_at"],
        }

    def eod_batch_for_date(self, business_date):
        row = self.repo.one(
            "SELECT * FROM batch_run WHERE business_date=?",
            (str(business_date),))
        return self._batch_run_dict(row, replayed=True) if row else None

    def eod_batch_latest(self):
        row = self.repo.one(
            "SELECT * FROM batch_run ORDER BY batch_run_id DESC LIMIT 1")
        return self._batch_run_dict(row) if row else None

    def run_eod_batch(self, business_date_value, actor, corr):
        """Run (or replay) the EOD batch for one business date.

        Returns the run dict; ``replayed`` is True when the date had
        already completed and nothing was posted again.
        """
        from .service import now  # local: service imports this module
        biz = parse_date(business_date_value, "business_date")
        existing = self.repo.one(
            "SELECT * FROM batch_run WHERE business_date=?",
            (biz.isoformat(),))
        if existing:
            if existing["status"] != "completed":
                raise BankError(
                    "BATCH_STATE_CONFLICT",
                    f"EOD batch for {biz} is {existing['status']}; "
                    "investigate before re-running.", 409)
            return self._batch_run_dict(existing, replayed=True)

        accounts = self._batch_accounts()
        int_exp = self.internal_account("INT-INTEREST-EXPENSE")
        fee_inc = self.internal_account("INT-FEE-INCOME")
        if int_exp is None or fee_inc is None:
            raise BankError("INTERNAL_ERROR",
                            "Internal batch accounts are not seeded.", 500)
        extract = build_extract(biz, accounts, int_exp["account_id"],
                                fee_inc["account_id"])
        postings_text, report_text, engine = run_engine(extract)
        items, exceptions, totals = parse_postings(postings_text, biz)
        # Validate every record against live accounts before posting
        # anything: the file is imported whole or not at all.
        known = {a["account_id"]: a for a in accounts}
        contras = {"interest": int_exp["account_id"],
                   "fee": fee_inc["account_id"]}
        for item in items:
            if item["account_id"] not in known or \
                    item["contra_account_id"] != contras[item["kind"]]:
                raise BankError("BATCH_OUTPUT_INVALID",
                                "Posting record references an unknown "
                                "account or wrong contra account.", 500)

        cur = self.repo.execute(
            "INSERT INTO batch_run(business_date,engine,status,month_end,"
            "accounts_processed,interest_total_minor,fee_total_minor,"
            "fee_skipped_count,input_extract,output_postings,report_text,"
            "correlation_id,created_at) VALUES(?,?, 'running',?,?,?,?,?,"
            "?,?,?,?,?)",
            (biz.isoformat(), engine, int(is_month_end(biz)),
             len(accounts), totals["interest_total_minor"],
             totals["fee_total_minor"], totals["fee_skipped_count"],
             extract, postings_text, report_text, corr, now()))
        run_id = cur.lastrowid
        engine_note = ("COBOL LILEOD01" if engine == ENGINE_COBOL
                       else "Python simulation of COBOL LILEOD01 "
                            "(COBOL not executed)")
        for item in items:
            amount = item["amount_minor"]
            if item["kind"] == "interest":
                legs = [(item["account_id"], amount),
                        (item["contra_account_id"], -amount)]
                narrative = (f"EOD interest {biz} - savings 2.50% "
                             f"ACT/365 ({engine_note})")
            else:
                legs = [(item["account_id"], -amount),
                        (item["contra_account_id"], amount)]
                narrative = (f"EOD monthly account fee {biz} "
                             f"({engine_note})")
            entry_id = self.post_entry(
                f"eod_{item['kind']}", legs, corr, narrative,
                value_date=biz.isoformat())
            self.repo.execute(
                "INSERT INTO batch_run_item(batch_run_id,account_id,"
                "account_number,kind,amount_minor,contra_account_id,"
                "journal_entry_id,reason_code,detail) "
                "VALUES(?,?,?,?,?,?,?,NULL,?)",
                (run_id, item["account_id"], item["account_number"],
                 item["kind"], amount, item["contra_account_id"],
                 entry_id, narrative))
        for exc in exceptions:
            detail = ("Monthly fee skipped: account frozen."
                      if exc["reason_code"] == "FROZEN" else
                      "Monthly fee skipped: insufficient funds (AM04); "
                      "no partial fee charged.")
            self.repo.execute(
                "INSERT INTO batch_run_item(batch_run_id,account_id,"
                "account_number,kind,amount_minor,contra_account_id,"
                "journal_entry_id,reason_code,detail) "
                "VALUES(?,?,?,'fee_skipped',?,NULL,NULL,?,?)",
                (run_id, exc["account_id"], exc["account_number"],
                 exc["amount_minor"], exc["reason_code"], detail))
        self.repo.execute(
            "UPDATE batch_run SET status='completed' WHERE batch_run_id=?",
            (run_id,))
        self.audit(actor, "batch.eod.completed", "batch_run", run_id,
                   None, "completed", corr,
                   {"business_date": biz.isoformat(), "engine": engine,
                    "cobol_executed": engine == ENGINE_COBOL,
                    **totals})
        row = self.repo.one(
            "SELECT * FROM batch_run WHERE batch_run_id=?", (run_id,))
        return self._batch_run_dict(row, replayed=False)

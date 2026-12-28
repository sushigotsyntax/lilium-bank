"""Account statements (LIL-FR-25/26, slice 2).

A statement is derived from ledger postings for one account and period:
opening balance (OPBD) is the sum of postings booked before the period,
each entry carries a running balance, and the closing balance (CLBD)
must satisfy the signed equation CLBD = OPBD + credits - debits.
Balances are never stored; this module only reads postings.

The XML export is camt.053.001.08-*flavoured*: a documented subset
(account IBAN, OPBD/CLBD balances, entry amounts with credit/debit
indicators, booking/value dates, account servicer references and
related parties where known) that MXscope validates, including its
signed balance-equation rule. It is not full camt.053 scheme
conformance and Lilium Bank is fictional; synthetic data only.
"""
import uuid
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

from . import BANK_BIC, BANK_NAME
from .errors import BankError

CAMT053_NS = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.08"
ET.register_namespace("", CAMT053_NS)

_INTERNAL_LABELS = {
    "INT-EQUITY": "Lilium Bank (opening equity)",
    "INT-SUSPENSE": "SEPA suspense account",
    "INT-FEE-INCOME": "Lilium Bank (fee income)",
    "INT-SETTLEMENT": "SEPA settlement account",
}


def _parse_date(value, field):
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    try:
        parsed = datetime.strptime(str(value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise BankError(
            "VALIDATION_FAILED",
            f"{field} must be a date like 2026-12-28.", 400)
    if parsed.isoformat() != str(value):
        raise BankError(
            "VALIDATION_FAILED",
            f"{field} must be a date like 2026-12-28.", 400)
    return parsed


def _counterparties(svc, entry_id, account_id):
    """Who was on the other side of this journal entry, where known."""
    transfer = svc.repo.one(
        "SELECT * FROM transfer WHERE journal_entry_id=?", (entry_id,))
    others = svc.repo.all(
        "SELECT p.amount_minor, a.account_id, a.account_number, a.iban, "
        "a.account_type FROM posting p JOIN account a "
        "ON a.account_id=p.account_id WHERE p.entry_id=? "
        "AND p.account_id!=? ORDER BY p.sequence_no",
        (entry_id, account_id))
    parties = []
    for row in others:
        party = {"name": None, "iban": row["iban"],
                 "account_number": row["account_number"],
                 "account_type": row["account_type"],
                 "amount_minor": row["amount_minor"]}
        if row["account_type"] == "internal":
            party["name"] = _INTERNAL_LABELS.get(
                row["account_number"], row["account_number"])
            # An external transfer's creditor is the real counterparty;
            # the suspense leg is plumbing, so name the creditor instead.
            if (transfer is not None
                    and row["account_number"] == "INT-SUSPENSE"
                    and transfer["creditor_name"]):
                party["name"] = transfer["creditor_name"]
                party["iban"] = transfer["creditor_iban"]
        else:
            holder = svc.repo.one(
                "SELECT c.legal_name FROM account_holder h "
                "JOIN customer c ON c.customer_id=h.customer_id "
                "WHERE h.account_id=? ORDER BY h.customer_id LIMIT 1",
                (row["account_id"],))
            party["name"] = holder["legal_name"] if holder else None
        parties.append(party)
    # A return/reversal entry has no transfer row of its own pointing at
    # the creditor; the narrative carries the reason code instead.
    return parties


def build_statement(svc, account_id, date_from=None, date_to=None):
    """Statement dict for one account/period, derived from postings."""
    account = svc.account(account_id)  # raises NOT_FOUND
    period_to = _parse_date(date_to, "date_to") or datetime.now(
        timezone.utc).date()
    period_from = _parse_date(date_from, "date_from")
    if period_from is None:
        first = svc.repo.one(
            "SELECT MIN(j.value_date) d FROM posting p "
            "JOIN journal_entry j ON j.entry_id=p.entry_id "
            "WHERE p.account_id=?", (account_id,))
        period_from = (_parse_date(first["d"], "date_from")
                       if first and first["d"] else period_to)
    if period_from > period_to:
        raise BankError(
            "VALIDATION_FAILED",
            "date_from must not be after date_to.", 400)

    opening = svc.repo.one(
        "SELECT COALESCE(SUM(p.amount_minor),0) s FROM posting p "
        "JOIN journal_entry j ON j.entry_id=p.entry_id "
        "WHERE p.account_id=? AND j.value_date<?",
        (account_id, period_from.isoformat()))["s"]
    rows = svc.repo.all(
        "SELECT p.posting_id, p.entry_id, p.amount_minor, p.currency, "
        "j.entry_type, j.value_date, j.booking_timestamp, j.narrative, "
        "j.reverses_entry_id FROM posting p "
        "JOIN journal_entry j ON j.entry_id=p.entry_id "
        "WHERE p.account_id=? AND j.value_date>=? AND j.value_date<=? "
        "ORDER BY j.value_date, p.posting_id",
        (account_id, period_from.isoformat(), period_to.isoformat()))

    entries = []
    running = opening
    credits = debits = 0
    for row in rows:
        amount = row["amount_minor"]
        running += amount
        if amount > 0:
            credits += amount
        else:
            debits += -amount
        parties = _counterparties(svc, row["entry_id"], account_id)
        entries.append({
            "posting_id": row["posting_id"],
            "entry_id": row["entry_id"],
            "reference": f"LIL-{row['entry_id']:06d}-{row['posting_id']:06d}",
            "entry_type": row["entry_type"],
            "booking_date": row["value_date"],
            "booking_timestamp": row["booking_timestamp"],
            "value_date": row["value_date"],
            "narrative": row["narrative"],
            "reverses_entry_id": row["reverses_entry_id"],
            "amount_minor": amount,
            "credit_debit": "CRDT" if amount > 0 else "DBIT",
            "running_balance_minor": running,
            "counterparty": parties[0] if parties else None,
            "counterparties": parties,
        })

    closing = opening + credits - debits
    owner = svc.repo.one(
        "SELECT c.legal_name, c.customer_number FROM account_holder h "
        "JOIN customer c ON c.customer_id=h.customer_id "
        "WHERE h.account_id=? ORDER BY h.customer_id LIMIT 1",
        (account_id,))
    return {
        "statement_id": (
            f"LIL-{account['account_number']}-"
            f"{period_from:%Y%m%d}-{period_to:%Y%m%d}"),
        "bank": {"name": BANK_NAME, "bic": BANK_BIC, "fictional": True},
        "account": {
            "account_id": account["account_id"],
            "account_number": account["account_number"],
            "iban": account["iban"],
            "bic": account.get("bic") or BANK_BIC,
            "account_type": account["account_type"],
            "currency": account["currency"],
            "owner_name": owner["legal_name"] if owner else None,
            "customer_number": owner["customer_number"] if owner else None,
        },
        "period": {"from": period_from.isoformat(),
                   "to": period_to.isoformat()},
        "currency": account["currency"],
        "opening_balance_minor": opening,
        "closing_balance_minor": closing,
        "total_credits_minor": credits,
        "total_debits_minor": debits,
        "entry_count": len(entries),
        "entries": entries,
        # The proof a reader (or MXscope's MXV037) can check:
        # CLBD = OPBD + credits - debits, signed.
        "balance_proof": {
            "equation": "CLBD = OPBD + credits - debits",
            "holds": closing == running,
            "opening_balance_minor": opening,
            "total_credits_minor": credits,
            "total_debits_minor": debits,
            "closing_balance_minor": closing,
        },
        "scope_note": (
            "camt.053-flavoured subset validated by MXscope; "
            "not scheme-certified. Fictional bank, synthetic data."),
    }


def _eur(minor):
    """Minor units to a camt amount string, sign carried separately."""
    minor = abs(int(minor))
    return f"{minor // 100}.{minor % 100:02d}"


def _sub(parent, tag, text=None, **attrs):
    el = ET.SubElement(parent, f"{{{CAMT053_NS}}}{tag}", attrs)
    if text is not None:
        el.text = str(text)
    return el


def _balance(stmt_el, code, minor, currency, on_date):
    bal = _sub(stmt_el, "Bal")
    tp = _sub(bal, "Tp")
    cd_or_prtry = _sub(tp, "CdOrPrtry")
    _sub(cd_or_prtry, "Cd", code)
    _sub(bal, "Amt", _eur(minor), Ccy=currency)
    _sub(bal, "CdtDbtInd", "CRDT" if minor >= 0 else "DBIT")
    dt = _sub(bal, "Dt")
    _sub(dt, "Dt", on_date)


def camt053_xml(statement, created_at=None):
    """Render a statement dict as camt.053.001.08-flavoured XML."""
    account = statement["account"]
    if not account.get("iban"):
        raise BankError(
            "VALIDATION_FAILED",
            "camt.053 export needs an IBAN account; internal accounts "
            "have statements in JSON only.", 422)
    currency = statement["currency"]
    period_from = date.fromisoformat(statement["period"]["from"])
    period_to = date.fromisoformat(statement["period"]["to"])
    created = created_at or datetime.now(timezone.utc)

    root = ET.Element(f"{{{CAMT053_NS}}}Document")
    body = _sub(root, "BkToCstmrStmt")
    grp_hdr = _sub(body, "GrpHdr")
    _sub(grp_hdr, "MsgId",
         f"LILIUM-{uuid.uuid4().hex[:16].upper()}")
    _sub(grp_hdr, "CreDtTm", created.strftime("%Y-%m-%dT%H:%M:%S+00:00"))

    stmt = _sub(body, "Stmt")
    _sub(stmt, "Id", statement["statement_id"][:35])
    acct = _sub(stmt, "Acct")
    acct_id = _sub(acct, "Id")
    _sub(acct_id, "IBAN", account["iban"])
    _sub(acct, "Ccy", currency)
    if account.get("owner_name"):
        ownr = _sub(acct, "Ownr")
        _sub(ownr, "Nm", account["owner_name"][:70])
    svcr = _sub(acct, "Svcr")
    fin = _sub(svcr, "FinInstnId")
    _sub(fin, "BICFI", account.get("bic") or BANK_BIC)

    _balance(stmt, "OPBD", statement["opening_balance_minor"], currency,
             (period_from - timedelta(days=1)).isoformat())
    _balance(stmt, "CLBD", statement["closing_balance_minor"], currency,
             period_to.isoformat())

    summary = _sub(stmt, "TxsSummry")
    total = _sub(summary, "TtlNtries")
    _sub(total, "NbOfNtries", statement["entry_count"])
    _sub(total, "Sum", _eur(statement["total_credits_minor"]
                            + statement["total_debits_minor"]))
    credit_entries = [e for e in statement["entries"]
                      if e["credit_debit"] == "CRDT"]
    debit_entries = [e for e in statement["entries"]
                     if e["credit_debit"] == "DBIT"]
    ttl_cdt = _sub(summary, "TtlCdtNtries")
    _sub(ttl_cdt, "NbOfNtries", len(credit_entries))
    _sub(ttl_cdt, "Sum", _eur(statement["total_credits_minor"]))
    ttl_dbt = _sub(summary, "TtlDbtNtries")
    _sub(ttl_dbt, "NbOfNtries", len(debit_entries))
    _sub(ttl_dbt, "Sum", _eur(statement["total_debits_minor"]))

    for entry in statement["entries"]:
        ntry = _sub(stmt, "Ntry")
        _sub(ntry, "Amt", _eur(entry["amount_minor"]), Ccy=currency)
        _sub(ntry, "CdtDbtInd", entry["credit_debit"])
        sts = _sub(ntry, "Sts")
        _sub(sts, "Cd", "BOOK")
        bookg = _sub(ntry, "BookgDt")
        _sub(bookg, "Dt", entry["booking_date"])
        val = _sub(ntry, "ValDt")
        _sub(val, "Dt", entry["value_date"])
        _sub(ntry, "AcctSvcrRef", entry["reference"])
        party = entry.get("counterparty")
        if party and (party.get("name") or party.get("iban")):
            details = _sub(ntry, "NtryDtls")
            tx = _sub(details, "TxDtls")
            rltd = _sub(tx, "RltdPties")
            # Money in: the counterparty is the debtor; money out: creditor.
            role = "Dbtr" if entry["credit_debit"] == "CRDT" else "Cdtr"
            party_el = _sub(rltd, role)
            if party.get("name"):
                _sub(party_el, "Nm", party["name"][:70])
            if party.get("iban"):
                acct_el = _sub(rltd, f"{role}Acct")
                id_el = _sub(acct_el, "Id")
                _sub(id_el, "IBAN", party["iban"])
            if entry.get("narrative"):
                rmt = _sub(tx, "RmtInf")
                _sub(rmt, "Ustrd", entry["narrative"][:140])
        if entry.get("narrative"):
            _sub(ntry, "AddtlNtryInf", entry["narrative"][:140])

    ET.indent(root, space="  ")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            + ET.tostring(root, encoding="unicode") + "\n")

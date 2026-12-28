"""Open Banking module (LIL-FR-30, ADR 0006): Berlin Group NextGenPSD2-
*inspired* AIS/PIS channel over Lilium's real (synthetic) ledger.

Honest scope, stated up front: this is not a Berlin Group conformance
implementation and Lilium is not a licensed ASPSP. There is no mTLS, no
eIDAS QWAC/QSEAL certificate checking, no request signing, no real SCA
device and no PSU redirect flow. TPP identity is an OAuth2
client-credentials grant against a seeded registry with synthetic secrets
(the same demo TPPs BankApiScope's mock ASPSP uses, so its client shapes
work unchanged); SCA is a deterministic approve/deny simulation hook, as
in BankApiScope. What *is* real is the data: AIS balances/transactions are
derived from ledger postings, and an authorised PIS payment posts through
the same double-entry ledger (and the same €0.50 external fee) as a
core-banking transfer. There is no second, mock balance anywhere.

Routes live under ``/api/v1/open-banking`` (Lilium's API convention,
docs/api-spec.md) with ``/v1`` + ``/oauth2/token`` aliases matching
BankApiScope's mock-ASPSP paths, so its test framework can drive Lilium
by changing only the base URL. Errors use the Berlin-style
``tppMessages`` shape on both prefixes.
"""
import hashlib, json, logging, secrets, uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from bottle import request, response

from . import BANK_BIC
from .errors import BankError
from .iban import valid_iban
from .service import EXTERNAL_FEE_MINOR, now

log = logging.getLogger("lilium.open_banking")

TOKEN_TTL_SECONDS = 3600
SCOPES = ("ais", "pis", "cbpii")

# Seeded TPP registry. Secrets are synthetic, published in the README on
# purpose (fictional bank, demo channel — hiding them would only slow
# tests down), and identical to BankApiScope's mock so one client config
# drives both. Only SHA-256 hashes are stored.
SEEDED_TPPS = [
    ("tpp-ais-demo", "ais-demo-secret", "Demo AISP", ("ais",)),
    ("tpp-pis-demo", "pis-demo-secret", "Demo PISP", ("pis", "cbpii")),
    ("tpp-full-demo", "full-demo-secret", "Demo AISP+PISP",
     ("ais", "pis", "cbpii")),
]


def _hash(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def seed_tpps(repo):
    """Idempotent: safe on every boot and after a demo reset, including
    against a pre-existing database that predates this module."""
    for client_id, secret, name, roles in SEEDED_TPPS:
        repo.execute(
            "INSERT OR IGNORE INTO tpp_client"
            "(client_id,name,secret_hash,roles,status,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (client_id, name, _hash(secret), " ".join(roles), "active", now()))


class OBError(Exception):
    """Berlin-style error: {"tppMessages": [{category, code, text}]}."""

    def __init__(self, status, code, text, category="ERROR"):
        super().__init__(text)
        self.status, self.code, self.text, self.category = (
            status, code, text, category)

    def to_body(self, correlation_id):
        return {"tppMessages": [{"category": self.category,
                                  "code": self.code, "text": self.text}],
                "correlationId": correlation_id}


def _format_error(text):
    return OBError(400, "FORMAT_ERROR", text)


def _unauthorised(text="Missing or invalid access token."):
    return OBError(401, "UNAUTHORISED", text)


def _service_blocked(text):
    return OBError(403, "SERVICE_BLOCKED", text)


def _consent_invalid(text):
    return OBError(403, "CONSENT_INVALID", text)


def _resource_unknown(text):
    return OBError(404, "RESOURCE_UNKNOWN", text)


def amount_str(minor):
    """Integer minor units -> Berlin decimal string, e.g. 250000 -> '2500.00'."""
    sign = "-" if minor < 0 else ""
    minor = abs(minor)
    return f"{sign}{minor // 100}.{minor % 100:02d}"


def parse_amount_minor(value):
    """Decimal string -> minor units, exactly; floats are refused."""
    if value is None or isinstance(value, bool) or isinstance(value, float):
        raise _format_error(
            "instructedAmount.amount must be a decimal string, never a float.")
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        raise _format_error("instructedAmount.amount is not a valid amount.")
    if amount <= 0 or -amount.as_tuple().exponent > 2:
        raise _format_error(
            "instructedAmount.amount must be positive with at most two "
            "decimal places.")
    return int(amount * 100)


def _parse_valid_until(value):
    if value is None:
        return datetime.now(timezone.utc) + timedelta(days=90)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise _format_error("validUntil must be an ISO 8601 date or date-time.")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class OpenBankingService:
    """AIS/PIS rules over BankService. No HTTP here; routes below adapt."""

    def __init__(self, bank, clock=None):
        self.bank = bank
        self.repo = bank.repo
        # Injectable clock (returns an aware datetime) so the
        # frequencyPerDay calendar-day boundary is testable; the
        # default is real UTC now. Optional kwarg: existing
        # OpenBankingService(bank) construction is unchanged.
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _log(self, event, corr, **fields):
        # Structured JSON, metadata only — never secrets or bodies.
        log.info(json.dumps({"event": event, "correlation_id": corr,
                             **fields}, default=str))

    def _audit(self, client_id, action, entity, eid, before, after, corr,
               detail=None):
        self.bank.audit(("tpp", client_id), action, entity, eid, before,
                        after, corr, detail)

    # ---- TPP registry + OAuth2 client-credentials --------------------
    def issue_token(self, client_id, client_secret, grant_type, scope, corr):
        if grant_type != "client_credentials":
            raise OBError(400, "UNSUPPORTED_GRANT_TYPE",
                          "Only client_credentials is supported.")
        row = self.repo.one(
            "SELECT * FROM tpp_client WHERE client_id=? AND status='active'",
            (client_id or "",))
        if row is None or not secrets.compare_digest(
                row["secret_hash"], _hash(client_secret or "")):
            raise _unauthorised("Unknown TPP client or bad secret.")
        roles = set(row["roles"].split())
        aliases = {"accounts": "ais", "payments": "pis"}
        requested = {aliases.get(s, s) for s in (scope or "").split()} or roles
        if requested - roles:
            raise _service_blocked(
                "Requested scope exceeds this TPP's registered roles: "
                + ", ".join(sorted(requested - roles)) + ".")
        token = secrets.token_urlsafe(32)
        expires = datetime.now(timezone.utc) + timedelta(
            seconds=TOKEN_TTL_SECONDS)
        self.repo.execute(
            "INSERT INTO oauth_token(token_hash,client_id,scopes,expires_at,"
            "created_at) VALUES(?,?,?,?,?)",
            (_hash(token), client_id, " ".join(sorted(requested)),
             expires.isoformat(), now()))
        self._log("ob.token_issued", corr, client_id=client_id,
                  scopes=sorted(requested))
        return {"access_token": token, "token_type": "Bearer",
                "expires_in": TOKEN_TTL_SECONDS,
                "scope": " ".join(sorted(requested))}

    def authenticate(self, authorization, *required_scopes):
        if not authorization or not authorization.startswith("Bearer "):
            raise _unauthorised()
        row = self.repo.one(
            "SELECT * FROM oauth_token WHERE token_hash=?",
            (_hash(authorization[7:].strip()),))
        if row is None or row["expires_at"] < now():
            raise _unauthorised("Access token is unknown or expired.")
        scopes = set(row["scopes"].split())
        missing = [s for s in required_scopes if s not in scopes]
        if missing:
            raise _service_blocked(
                "Token lacks required scope(s): " + ", ".join(missing) + ".")
        return {"client_id": row["client_id"], "scopes": scopes}

    # ---- PSU / accounts (real ledger data) ---------------------------
    def _psu(self):
        """The demo PSU is Lily Luu; consent binds to her customer record."""
        row = self.repo.one(
            "SELECT customer_id FROM customer WHERE legal_name='Lily Luu'") \
            or self.repo.one(
                "SELECT customer_id FROM customer ORDER BY customer_id LIMIT 1")
        if row is None:
            raise _resource_unknown("No PSU is seeded at this ASPSP.")
        return row["customer_id"]

    def _account_by_iban(self, iban):
        return self.repo.one(
            "SELECT * FROM account WHERE iban=? AND account_type!='internal'",
            ("".join(str(iban or "").split()).upper(),))

    def _psu_accounts(self, customer_id):
        return self.bank.accounts_for(customer_id)

    # ---- consent lifecycle -------------------------------------------
    # received -> valid (SCA approve) | rejected (SCA deny)
    # received|valid -> expired (validUntil passes) | terminatedByTpp (DELETE)
    def create_consent(self, token, body, corr):
        if not isinstance(body, dict):
            raise _format_error("Consent body must be a JSON object.")
        access = body.get("access") or {}
        if not isinstance(access, dict):
            raise _format_error("access must be a JSON object.")
        customer_id = self._psu()
        if access.get("allAccounts") == "allAccounts":
            accounts = ["*"]
        else:
            ibans = []
            for key in ("accounts", "balances", "transactions"):
                for entry in access.get(key) or []:
                    if isinstance(entry, dict) and entry.get("iban"):
                        iban = "".join(entry["iban"].split()).upper()
                        if iban not in ibans:
                            ibans.append(iban)
            if not ibans or any(not valid_iban(i) for i in ibans):
                raise _format_error(
                    "access.accounts must list valid IBANs, or use "
                    "allAccounts.")
            held = {a["iban"] for a in self._psu_accounts(customer_id)}
            unknown = [i for i in ibans if i not in held]
            if unknown:
                raise _format_error(
                    "access.accounts IBAN is not held by the PSU at Lilium: "
                    + ", ".join(unknown) + ".")
            accounts = ibans
        valid_until = _parse_valid_until(body.get("validUntil"))
        frequency = body.get("frequencyPerDay", 4)
        if isinstance(frequency, bool) or not isinstance(frequency, int) \
                or not 1 <= frequency <= 100:
            raise _format_error(
                "frequencyPerDay must be an integer between 1 and 100.")
        consent_id = "consent-" + uuid.uuid4().hex
        with self.repo.transaction():
            self.repo.execute(
                "INSERT INTO ob_consent(consent_id,client_id,customer_id,"
                "access_accounts,recurring,valid_until,frequency_per_day,status,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (consent_id, token["client_id"], customer_id,
                 json.dumps(accounts), 1 if body.get("recurringIndicator") else 0,
                 valid_until.isoformat(), frequency, "received", now(), now()))
            self._audit(token["client_id"], "ob.consent.created", "ob_consent",
                        consent_id, None, "received", corr,
                        {"access": accounts})
        self._log("ob.consent_created", corr, consent_id=consent_id,
                  client_id=token["client_id"])
        return self._consent_view(self._consent_row(consent_id))

    def _consent_row(self, consent_id):
        return self.repo.one(
            "SELECT * FROM ob_consent WHERE consent_id=?", (consent_id,))

    def _refresh_consent(self, row, corr):
        """Expiry is evaluated on read: a consent past validUntil is
        expired whether or not anyone ran a batch job."""
        if row["status"] in ("received", "valid") \
                and row["valid_until"] < now():
            with self.repo.transaction():
                self.repo.execute(
                    "UPDATE ob_consent SET status='expired',updated_at=? "
                    "WHERE consent_id=?", (now(), row["consent_id"]))
                self._audit(row["client_id"], "ob.consent.expired", "ob_consent",
                            row["consent_id"], row["status"], "expired", corr)
                return self._consent_row(row["consent_id"])
        return row

    def _owned_consent(self, token, consent_id, corr):
        row = self._consent_row(consent_id)
        if row is None or row["client_id"] != token["client_id"]:
            raise _resource_unknown(f"Consent {consent_id} is unknown.")
        return self._refresh_consent(row, corr)

    def _consent_view(self, row):
        accounts = json.loads(row["access_accounts"])
        return {
            "consentId": row["consent_id"],
            "consentStatus": row["status"],
            "access": ({"allAccounts": "allAccounts"} if accounts == ["*"]
                       else {"accounts": [{"iban": i} for i in accounts]}),
            "recurringIndicator": bool(row["recurring"]),
            "validUntil": row["valid_until"],
            "frequencyPerDay": row["frequency_per_day"],
            "_links": {
                "scaRedirect": {"href": "/api/v1/open-banking/consents/"
                                f"{row['consent_id']}/authorisations"},
                "status": {"href": "/api/v1/open-banking/consents/"
                           f"{row['consent_id']}/status"},
            },
        }

    def get_consent(self, token, consent_id, corr):
        return self._consent_view(self._owned_consent(token, consent_id, corr))

    def consent_status(self, token, consent_id, corr):
        row = self._owned_consent(token, consent_id, corr)
        return {"consentStatus": row["status"]}

    def delete_consent(self, token, consent_id, corr):
        row = self._owned_consent(token, consent_id, corr)
        if row["status"] != "terminatedByTpp":
            with self.repo.transaction():
                self.repo.execute(
                    "UPDATE ob_consent SET status='terminatedByTpp',updated_at=? "
                    "WHERE consent_id=?", (now(), consent_id))
                self._audit(token["client_id"], "ob.consent.terminatedByTpp",
                            "ob_consent", consent_id, row["status"],
                            "terminatedByTpp", corr)
            self._log("ob.consent_terminated", corr, consent_id=consent_id)
        return {"consentStatus": "terminatedByTpp"}

    def authorise_consent(self, token, consent_id, decision, corr):
        """SCA simulation hook (labelled as such): the test/demo states the
        PSU's decision explicitly. A real ASPSP redirects the PSU to its
        own SCA; that flow is out of scope (ADR 0006)."""
        if decision not in ("approve", "deny"):
            raise _format_error(
                "SCA simulation requires decision 'approve' or 'deny'.")
        row = self._owned_consent(token, consent_id, corr)
        if row["status"] == "expired":
            return {"consentId": consent_id, "consentStatus": "expired",
                    "scaStatus": "failed",
                    "tppMessages": [{"category": "WARNING",
                                     "code": "CONSENT_EXPIRED",
                                     "text": "Consent validUntil has passed."}]}
        if row["status"] != "received":
            raise _consent_invalid(
                f"Consent in status '{row['status']}' cannot be authorised.")
        status = "valid" if decision == "approve" else "rejected"
        sca = "finalised" if decision == "approve" else "failed"
        with self.repo.transaction():
            self.repo.execute(
                "UPDATE ob_consent SET status=?,sca_status=?,updated_at=? "
                "WHERE consent_id=?", (status, sca, now(), consent_id))
            self._audit(token["client_id"], f"ob.consent.sca.{decision}",
                        "ob_consent", consent_id, "received", status, corr)
            self._log("ob.consent_sca", corr, consent_id=consent_id,
                  decision=decision, status=status)
        return {"consentId": consent_id, "consentStatus": status,
                "scaStatus": sca}

    # ---- AIS ----------------------------------------------------------
    def _ais_consent(self, token, consent_id, corr):
        if not consent_id:
            raise _consent_invalid("Consent-ID header is required for AIS "
                                   "access.")
        row = self._owned_consent(token, consent_id, corr)
        if row["status"] != "valid":
            raise _consent_invalid(
                f"Consent status is '{row['status']}', not 'valid'.")
        self._count_ais_access(row, corr)
        return row

    def _count_ais_access(self, consent, corr):
        """Enforce frequencyPerDay: at most that many AIS accesses
        (accounts/account/balances/transactions requests) per consent
        per UTC calendar day. Check-and-increment is one transaction,
        so concurrent accesses cannot both slip past the limit. The
        access that would exceed the limit is refused with the
        Berlin-style 429 ACCESS_EXCEEDED and is not counted."""
        limit = consent["frequency_per_day"]
        if limit is None:
            limit = 4
        today = self._clock().date().isoformat()
        with self.repo.transaction():
            row = self.repo.one(
                "SELECT access_count FROM ob_consent_access "
                "WHERE consent_id=? AND access_date=?",
                (consent["consent_id"], today))
            used = row["access_count"] if row else 0
            if used >= limit:
                raise OBError(
                    429, "ACCESS_EXCEEDED",
                    f"frequencyPerDay limit of {limit} AIS accesses "
                    f"for this consent is exhausted for {today} (UTC); "
                    "retry on the next calendar day or with a new "
                    "consent.")
            self.repo.execute(
                "INSERT INTO ob_consent_access(consent_id,access_date,"
                "access_count) VALUES(?,?,1) ON CONFLICT(consent_id,"
                "access_date) DO UPDATE SET "
                "access_count=access_count+1",
                (consent["consent_id"], today))
        self._log("ob.ais_access", corr, consent_id=consent["consent_id"],
                  access_date=today, used=used + 1, limit=limit)

    def _consented_accounts(self, consent):
        access = json.loads(consent["access_accounts"])
        accounts = self._psu_accounts(consent["customer_id"])
        if access == ["*"]:
            return accounts
        return [a for a in accounts if a["iban"] in access]

    @staticmethod
    def _account_view(account, owner_name):
        return {
            "resourceId": str(account["account_id"]),
            "iban": account["iban"],
            "bic": account.get("bic") or BANK_BIC,
            "currency": account["currency"],
            "ownerName": owner_name,
            "product": ("Current account" if account["account_type"] == "current"
                        else "Savings account"),
            "cashAccountType": "CACC",
            "status": account["status"],
            "_links": {
                "balances": {"href": "/api/v1/open-banking/accounts/"
                             f"{account['account_id']}/balances"},
                "transactions": {"href": "/api/v1/open-banking/accounts/"
                                 f"{account['account_id']}/transactions"},
            },
        }

    def ais_accounts(self, token, consent_id, corr):
        consent = self._ais_consent(token, consent_id, corr)
        owner = self.bank.customer(consent["customer_id"])["legal_name"]
        return {"accounts": [self._account_view(a, owner)
                             for a in self._consented_accounts(consent)]}

    def _ais_account(self, token, consent_id, account_id, corr):
        consent = self._ais_consent(token, consent_id, corr)
        for account in self._consented_accounts(consent):
            if str(account["account_id"]) == str(account_id) \
                    or account["iban"] == str(account_id).upper():
                return consent, account
        # Not-yours and not-found are the same shape (api-spec §1).
        raise _resource_unknown(f"Account {account_id} is unknown.")

    def ais_account(self, token, consent_id, account_id, corr):
        consent, account = self._ais_account(token, consent_id, account_id, corr)
        owner = self.bank.customer(consent["customer_id"])["legal_name"]
        return {"account": self._account_view(account, owner)}

    def ais_balances(self, token, consent_id, account_id, corr):
        _, account = self._ais_account(token, consent_id, account_id, corr)
        booked = self.bank.balance(account["account_id"])  # derived, ADR 0002
        available = booked + account["overdraft_limit_minor"]
        return {
            "account": {"iban": account["iban"]},
            "balances": [
                {"balanceType": "closingBooked",
                 "balanceAmount": {"currency": account["currency"],
                                   "amount": amount_str(booked)},
                 "amountMinor": booked},
                {"balanceType": "interimAvailable",
                 "balanceAmount": {"currency": account["currency"],
                                   "amount": amount_str(available)},
                 "amountMinor": available},
            ],
        }

    def ais_transactions(self, token, consent_id, account_id, corr,
                         page=1, page_size=10, date_from=None, date_to=None):
        _, account = self._ais_account(token, consent_id, account_id, corr)
        rows = self.repo.all(
            "SELECT p.posting_id,p.amount_minor,p.currency,j.entry_type,"
            "j.value_date,j.booking_timestamp,j.narrative,"
            "t.creditor_name,t.creditor_iban,t.remittance_information,"
            "t.end_to_end_reference FROM posting p "
            "JOIN journal_entry j ON j.entry_id=p.entry_id "
            "LEFT JOIN transfer t ON t.journal_entry_id=j.entry_id "
            "WHERE p.account_id=? ORDER BY p.posting_id DESC",
            (account["account_id"],))
        booked = []
        for r in rows:
            if date_from and r["value_date"] < date_from:
                continue
            if date_to and r["value_date"] > date_to:
                continue
            entry = {
                "transactionId": str(r["posting_id"]),
                "bookingDate": r["value_date"],
                "valueDate": r["value_date"],
                "transactionAmount": {
                    "currency": r["currency"],
                    "amount": amount_str(r["amount_minor"])},
                "amountMinor": r["amount_minor"],
                "creditDebitIndicator":
                    "CRDT" if r["amount_minor"] > 0 else "DBIT",
                "remittanceInformationUnstructured":
                    r["remittance_information"] or r["narrative"] or "",
                "bankTransactionCode": r["entry_type"],
            }
            if r["end_to_end_reference"]:
                entry["endToEndId"] = r["end_to_end_reference"]
            if r["creditor_name"]:
                entry["creditorName"] = r["creditor_name"]
            if r["creditor_iban"]:
                entry["creditorAccount"] = {"iban": r["creditor_iban"]}
            booked.append(entry)
        page = max(1, page)
        page_size = min(100, max(1, page_size))
        start = (page - 1) * page_size
        links = {}
        if start + page_size < len(booked):
            links["next"] = {"href": "/api/v1/open-banking/accounts/"
                             f"{account['account_id']}/transactions"
                             f"?page={page + 1}&pageSize={page_size}"}
        return {"account": {"iban": account["iban"]},
                "transactions": {"booked": booked[start:start + page_size],
                                 "pending": []},
                "page": page, "pageSize": page_size, "total": len(booked),
                "_links": links}

    # ---- PIS ----------------------------------------------------------
    def initiate_payment(self, token, body, idempotency_key, corr):
        if not isinstance(body, dict):
            raise _format_error("Payment body must be a JSON object.")
        debtor_iban = "".join(
            str((body.get("debtorAccount") or {}).get("iban") or "")
            .split()).upper()
        creditor_iban = "".join(
            str((body.get("creditorAccount") or {}).get("iban") or "")
            .split()).upper()
        creditor_name = body.get("creditorName")
        instructed = body.get("instructedAmount") or {}
        amount_minor = parse_amount_minor(instructed.get("amount"))
        if instructed.get("currency") != "EUR":
            raise _format_error("Only EUR SEPA credit transfers are supported.")
        if not valid_iban(debtor_iban):
            raise _format_error("debtorAccount.iban is not a valid IBAN.")
        if not valid_iban(creditor_iban):
            raise _format_error("creditorAccount.iban is not a valid IBAN.")
        if not creditor_name or not isinstance(creditor_name, str):
            raise _format_error("creditorName is required.")
        debtor = self._account_by_iban(debtor_iban)
        if debtor is None:
            raise OBError(422, "RESOURCE_UNKNOWN",
                          "Debtor account is not held at this ASPSP.")
        if debtor["currency"] != "EUR":
            # PIS is EUR SEPA only (slice 6): a GBP debtor (or a GBP
            # internal creditor, checked below) is refused clearly at
            # initiation, not discovered at SCA.
            raise _format_error(
                "PIS supports EUR debtor accounts only; GBP payments "
                "are not supported yet - convert to EUR first.")
        _creditor_peek = self._account_by_iban(creditor_iban)
        if _creditor_peek is not None and _creditor_peek["currency"] != "EUR":
            raise _format_error(
                "PIS creditor account at this ASPSP is not EUR; "
                "cross-currency PIS is not supported.")
        # Idempotency-Key is optional on the Berlin-style surface (unlike
        # Lilium's core API, ADR 0004/0006); when present, same key + same
        # body replays, same key + different body conflicts. The SCA
        # authorisation step is separately state-guarded, so a payment can
        # never post twice either way.
        request_hash = _hash(json.dumps(body, sort_keys=True))
        if idempotency_key:
            existing = self.repo.one(
                "SELECT * FROM ob_payment WHERE client_id=? AND "
                "idempotency_key=?", (token["client_id"], idempotency_key))
            if existing is not None:
                if existing["request_hash"] != request_hash:
                    raise OBError(
                        409, "IDEMPOTENCY_CONFLICT",
                        "Idempotency-Key was already used with a different "
                        "payment body.")
                self._log("ob.payment_replayed", corr,
                          payment_id=existing["payment_id"])
                return self._payment_view(existing), True
        internal = self._account_by_iban(creditor_iban)
        fee = 0 if internal is not None else EXTERNAL_FEE_MINOR
        payment_id = "payment-" + uuid.uuid4().hex
        with self.repo.transaction():
            self.repo.execute(
                "INSERT INTO ob_payment(payment_id,client_id,debtor_account_id,"
                "debtor_iban,creditor_iban,creditor_name,amount_minor,fee_minor,"
                "currency,remittance,status,idempotency_key,request_hash,"
                "correlation_id,created_at,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (payment_id, token["client_id"], debtor["account_id"], debtor_iban,
                 creditor_iban, creditor_name, amount_minor, fee, "EUR",
                 str(body.get("remittanceInformationUnstructured", "")), "RCVD",
                 idempotency_key, request_hash, corr, now(), now()))
            self._audit(token["client_id"], "ob.payment.initiated", "ob_payment",
                        payment_id, None, "RCVD", corr,
                        {"amount_minor": amount_minor, "fee_minor": fee})
            self._log("ob.payment_initiated", corr, payment_id=payment_id,
                  client_id=token["client_id"], amount_minor=amount_minor,
                  fee_minor=fee)
        return self._payment_view(self._payment_row(payment_id)), False

    def _payment_row(self, payment_id):
        return self.repo.one(
            "SELECT * FROM ob_payment WHERE payment_id=?", (payment_id,))

    def _owned_payment(self, token, payment_id):
        row = self._payment_row(payment_id)
        if row is None or row["client_id"] != token["client_id"]:
            raise _resource_unknown(f"Payment {payment_id} is unknown.")
        return row

    def _payment_view(self, row):
        view = {
            "paymentId": row["payment_id"],
            "transactionStatus": row["status"],
            "debtorAccount": {"iban": row["debtor_iban"]},
            "creditorAccount": {"iban": row["creditor_iban"]},
            "creditorName": row["creditor_name"],
            "instructedAmount": {"currency": row["currency"],
                                 "amount": amount_str(row["amount_minor"])},
            "amountMinor": row["amount_minor"],
            # Lilium extension, stated plainly: the €0.50 external fee is
            # visible before SCA, not discovered after it. 0 for internal.
            "feeAmount": {"currency": "EUR",
                          "amount": amount_str(row["fee_minor"])},
            "feeMinor": row["fee_minor"],
            "remittanceInformationUnstructured": row["remittance"] or "",
            "_links": {
                "scaRedirect": {"href": "/api/v1/open-banking/payments/"
                                "sepa-credit-transfers/"
                                f"{row['payment_id']}/authorisations"},
                "status": {"href": "/api/v1/open-banking/payments/"
                           "sepa-credit-transfers/"
                           f"{row['payment_id']}/status"},
            },
        }
        if row["transfer_id"]:
            transfer = self.bank.transfer(row["transfer_id"])
            view["transferId"] = row["transfer_id"]
            view["transferState"] = transfer["state"]
            view["endToEndId"] = transfer["end_to_end_reference"]
        if row["reason_code"]:
            view["reasonCode"] = row["reason_code"]
        return view

    def get_payment(self, token, payment_id):
        return self._payment_view(self._owned_payment(token, payment_id))

    def payment_status(self, token, payment_id):
        row = self._owned_payment(token, payment_id)
        return {"transactionStatus": row["status"]}

    def authorise_payment(self, token, payment_id, decision, corr):
        """SCA simulation hook. Approve posts through the core ledger:
        internal creditor = internal transfer (no fee); external creditor
        = SEPA-style external transfer, €0.50 fee posting, queued for
        settlement exactly like a core transfer. Insufficient funds (incl.
        fee) rejects the payment RJCT/AM04 and posts nothing."""
        if decision not in ("approve", "deny"):
            raise _format_error(
                "SCA simulation requires decision 'approve' or 'deny'.")
        row = self._owned_payment(token, payment_id)
        if row["status"] != "RCVD":
            raise OBError(409, "PAYMENT_NOT_AUTHORISABLE",
                          f"Payment in status {row['status']} cannot be "
                          "authorised.")
        if decision == "deny":
            self._set_payment(row, "RJCT", corr, sca="failed",
                              reason_code="CUST")
            return {**self._payment_view(self._payment_row(payment_id)),
                    "scaStatus": "failed"}
        actor = ("tpp", token["client_id"])
        # Ledger-level exactly-once: the core idempotency key is derived
        # from the payment id, so even a retried authorisation that
        # somehow passed the state guard would replay, not re-post.
        key = f"ob-{payment_id}"
        creditor = self._account_by_iban(row["creditor_iban"])
        try:
            if creditor is not None:
                transfer, _ = self.bank.internal_transfer(
                    row["debtor_account_id"], creditor["account_id"],
                    row["amount_minor"], row["remittance"] or "", actor, key,
                    corr)
            else:
                transfer, _ = self.bank.external_transfer(
                    row["debtor_account_id"], row["creditor_iban"],
                    row["creditor_name"], row["amount_minor"],
                    row["remittance"] or "", actor, key, corr)
        except BankError as exc:
            self._set_payment(row, "RJCT", corr, sca="finalised",
                              reason_code=exc.reason_code or exc.code)
            self._log("ob.payment_rejected", corr, payment_id=payment_id,
                      code=exc.code)
            return {**self._payment_view(self._payment_row(payment_id)),
                    "scaStatus": "finalised",
                    "tppMessages": [{"category": "WARNING", "code": exc.code,
                                     "text": exc.message}]}
        with self.repo.transaction():
            self.repo.execute(
                "UPDATE ob_payment SET status='ACTC',transfer_id=?,"
                "sca_status='finalised',updated_at=? WHERE payment_id=?",
                (transfer["transfer_id"], now(), payment_id))
            self._audit(token["client_id"], "ob.payment.authorised", "ob_payment",
                        payment_id, "RCVD", "ACTC", corr,
                        {"transfer_id": transfer["transfer_id"],
                         "transfer_state": transfer["state"]})
            self._log("ob.payment_authorised", corr, payment_id=payment_id,
                  transfer_id=transfer["transfer_id"],
                  transfer_state=transfer["state"])
        return {**self._payment_view(self._payment_row(payment_id)),
                "scaStatus": "finalised"}

    def _set_payment(self, row, status, corr, sca=None, reason_code=None):
        with self.repo.transaction():
            self.repo.execute(
                "UPDATE ob_payment SET status=?,sca_status=?,reason_code=?,"
                "updated_at=? WHERE payment_id=?",
                (status, sca, reason_code, now(), row["payment_id"]))
            self._audit(row["client_id"], f"ob.payment.{status.lower()}",
                        "ob_payment", row["payment_id"], row["status"], status,
                        corr, {"reason_code": reason_code})

    # ---- funds confirmation (CBPII flavour) ---------------------------
    def funds_confirmation(self, token, body, corr):
        if not isinstance(body, dict):
            raise _format_error("Funds-confirmation body must be a JSON object.")
        iban = "".join(str((body.get("account") or {}).get("iban") or "")
                       .split()).upper()
        instructed = body.get("instructedAmount") or {}
        amount_minor = parse_amount_minor(instructed.get("amount"))
        if instructed.get("currency") not in (None, "EUR"):
            raise _format_error("Only EUR is supported.")
        account = self._account_by_iban(iban)
        if account is None:
            raise _resource_unknown("Account is not held at this ASPSP.")
        if account["currency"] != "EUR":
            raise _format_error(
                "Funds confirmation is EUR only; this account is "
                f"{account['currency']}.")
        available = self.bank.balance(account["account_id"]) \
            + account["overdraft_limit_minor"]
        # Amount only, as in BankApiScope's mock; the €0.50 external fee is
        # a PIS-initiation disclosure (feeAmount), not part of this check.
        return {"fundsAvailable": available >= amount_minor}


def register_open_banking(app, bank, corr):
    """Mount OB routes on the Bottle app under both prefixes.

    ``corr`` is app.py's correlation-id helper: X-Correlation-ID wins,
    then X-Request-ID (BankApiScope sends the latter), else generated.
    Both headers are echoed on every OB response.
    """
    ob = OpenBankingService(bank)
    app.ob = ob

    def handle(fn, status=200):
        request.corr = corr()
        try:
            result = fn(request.corr)
        except OBError as exc:
            response.status = exc.status
            body = exc.to_body(request.corr)
        except BankError as exc:  # defensive: core errors keep OB shape
            response.status = exc.status
            body = OBError(exc.status, exc.code, exc.message).to_body(
                request.corr)
        except Exception:  # never an unhandled crash / gateway 502
            log.exception(json.dumps(
                {"event": "ob.unhandled_error",
                 "correlation_id": request.corr}))
            response.status = 500
            body = OBError(500, "INTERNAL_ERROR",
                           "Internal error; quote the correlation ID.").to_body(
                request.corr)
        else:
            response.status = status
            body = result
        response.content_type = "application/json"
        response.headers["X-Correlation-ID"] = request.corr
        response.headers["X-Request-ID"] = request.corr
        return json.dumps(body)

    def body():
        if isinstance(request.json, dict):
            return request.json
        if request.json is not None:
            raise _format_error("Request body must be a JSON object.")
        if request.forms:  # OAuth2 form-encoded token requests
            return dict(request.forms)
        return {}

    def token(*scopes):
        return ob.authenticate(request.headers.get("Authorization"), *scopes)

    def _int_query(name, default):
        try:
            return int(request.query.get(name, default))
        except (TypeError, ValueError):
            raise _format_error(f"{name} must be an integer.")

    def basic_client():
        auth = request.auth  # (user, password) or None
        return auth if auth else (None, None)

    for prefix in ("/api/v1/open-banking", "/v1"):
        app.post(prefix + "/oauth2/token", callback=lambda: handle(
            lambda c: ob.issue_token(
                body().get("client_id") or basic_client()[0],
                body().get("client_secret") or basic_client()[1],
                body().get("grant_type"), body().get("scope"), c)))
        app.post(prefix + "/consents", callback=lambda: handle(
            lambda c: ob.create_consent(token("ais"), body(), c), status=201))
        app.get(prefix + "/consents/<cid>", callback=lambda cid: handle(
            lambda c: ob.get_consent(token("ais"), cid, c)))
        app.delete(prefix + "/consents/<cid>", callback=lambda cid: handle(
            lambda c: ob.delete_consent(token("ais"), cid, c)))
        app.get(prefix + "/consents/<cid>/status",
                callback=lambda cid: handle(
                    lambda c: ob.consent_status(token("ais"), cid, c)))
        app.post(prefix + "/consents/<cid>/authorisations",
                 callback=lambda cid: handle(
                     lambda c: ob.authorise_consent(
                         token("ais"), cid, body().get("decision"), c)))
        app.get(prefix + "/accounts", callback=lambda: handle(
            lambda c: ob.ais_accounts(
                token("ais"), request.headers.get("Consent-ID"), c)))
        app.get(prefix + "/accounts/<aid>", callback=lambda aid: handle(
            lambda c: ob.ais_account(
                token("ais"), request.headers.get("Consent-ID"), aid, c)))
        app.get(prefix + "/accounts/<aid>/balances",
                callback=lambda aid: handle(
                    lambda c: ob.ais_balances(
                        token("ais"), request.headers.get("Consent-ID"),
                        aid, c)))
        app.get(prefix + "/accounts/<aid>/transactions",
                callback=lambda aid: handle(
                    lambda c: ob.ais_transactions(
                        token("ais"), request.headers.get("Consent-ID"), aid,
                        c,
                        page=_int_query("page", 1),
                        page_size=_int_query("pageSize", 10),
                        date_from=request.query.get("dateFrom") or None,
                        date_to=request.query.get("dateTo") or None)))
        app.post(prefix + "/payments/sepa-credit-transfers",
                 callback=lambda: _initiate())
        app.get(prefix + "/payments/sepa-credit-transfers/<pid>",
                callback=lambda pid: handle(
                    lambda c: ob.get_payment(token("pis"), pid)))
        app.get(prefix + "/payments/sepa-credit-transfers/<pid>/status",
                callback=lambda pid: handle(
                    lambda c: ob.payment_status(token("pis"), pid)))
        app.post(prefix + "/payments/sepa-credit-transfers/<pid>/"
                 "authorisations",
                 callback=lambda pid: handle(
                     lambda c: ob.authorise_payment(
                         token("pis"), pid, body().get("decision"), c)))
        app.post(prefix + "/funds-confirmations", callback=lambda: handle(
            lambda c: ob.funds_confirmation(token("cbpii"), body(), c)))

    def _initiate():
        request.corr = corr()
        try:
            view, replay = ob.initiate_payment(
                token("pis"), body(),
                request.headers.get("Idempotency-Key"), request.corr)
            response.status = 201  # replay returns the original 201, as the mock does
            payload = view
        except OBError as exc:
            response.status = exc.status
            payload = exc.to_body(request.corr)
        except BankError as exc:
            response.status = exc.status
            payload = OBError(exc.status, exc.code, exc.message).to_body(
                request.corr)
        except Exception:  # never an unhandled crash / gateway 502
            log.exception(json.dumps(
                {"event": "ob.unhandled_error",
                 "correlation_id": request.corr}))
            response.status = 500
            payload = OBError(500, "INTERNAL_ERROR",
                              "Internal error; quote the correlation ID.").to_body(
                request.corr)
        response.content_type = "application/json"
        response.headers["X-Correlation-ID"] = request.corr
        response.headers["X-Request-ID"] = request.corr
        return json.dumps(payload)

    # BankApiScope's mock mounts the token endpoint at the root.
    app.post("/oauth2/token", callback=lambda: handle(
        lambda c: ob.issue_token(
            body().get("client_id") or basic_client()[0],
            body().get("client_secret") or basic_client()[1],
            body().get("grant_type"), body().get("scope"), c)))
    return ob

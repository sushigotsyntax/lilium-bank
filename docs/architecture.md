# Lilium Bank — Architecture

> Fictional bank, synthetic data only. This document describes the target
> architecture and the honest demo variant. Decisions are recorded in
> [adr/](adr/); requirements in [requirements.md](requirements.md).

## 1. Decided stack

| Layer | Technology | Why it is here |
| --- | --- | --- |
| Language | Python | Decided; matches sibling tools |
| Web framework | Bottle | Small, explicit, no magic; routing and WSGI only |
| Templating | Jinja2 | Autoescaping on; server-rendered UI |
| Frontend | HTML/CSS/JavaScript | Progressive enhancement; core flows work without JS |
| Web server (prod shape) | Apache + mod_wsgi | Enterprise-typical deployment shape to learn and document |
| Database (target) | Oracle Database + PL/SQL | Core-banking realism; posting integrity enforced in the database |
| Cache / ephemeral | Redis | Session store and rate-limit counters where available; never a source of truth for money |
| Integration | REST APIs (JSON) | Documented in [api-spec.md](api-spec.md) |
| Containerisation | Docker | Reproducible dev environment, including Oracle XE |
| Legacy batch | COBOL (GnuCOBOL) | EOD interest/fee batch LILEOD01 with a fixed-width file contract, ADR 0007; labelled Python simulation only where cobc is absent |
| Observability | Structured JSON logging | Correlation IDs end to end, LIL-NFR-03 |

The stack is decided and not casually replaceable. Sequencing is flexible:
build vertical slices, do not install everything before the first working
transaction. See [ADR 0001](adr/0001-decided-stack.md).

## 2. Component view

```mermaid
flowchart TB
    subgraph Clients
        WEB[Customer / ops web UI<br/>Jinja2 templates]
        API[REST clients<br/>curl, tests, later TPPs]
    end
    subgraph Lilium core
        ROUTES[Bottle routes<br/>HTTP, authn/z, validation of shape]
        SVC[Service layer<br/>business rules, no HTTP, no SQL dialect]
        REPO[Repository interface<br/>persistence contract]
        AUDIT[Audit + structured logging<br/>correlation IDs]
    end
    subgraph Persistence
        ORA[(Oracle + PL/SQL<br/>target)]
        SQL[(SQLite adapter<br/>demo only)]
        RED[(Redis<br/>sessions, rate limits)]
    end
    subgraph Siblings
        MX[MXscope<br/>validates pain/pacs/camt]
        BAS[BankApiScope<br/>tests Open Banking flows]
        QA[QAlytics<br/>release gate from evidence]
    end
    WEB --> ROUTES
    API --> ROUTES
    ROUTES --> SVC
    SVC --> REPO
    SVC --> AUDIT
    REPO --> ORA
    REPO -. demo .-> SQL
    ROUTES -.-> RED
    SVC -. XML export .-> MX
    BAS -. later module .-> ROUTES
    QA -. JUnit + traceability .-> SVC
```

Layering rules:

- **Routes** translate HTTP ↔ service calls. They authenticate, authorise,
  parse and shape-validate input, and render responses. They contain no
  business rules and no SQL.
- **Service layer** owns the business rules from requirements §5. It is
  framework-free and database-dialect-free, so it is unit-testable without
  Bottle or Oracle (LIL-NFR-09).
- **Repository interface** is the persistence contract. Two adapters:
  Oracle (target) and SQLite (demo). Behavioural differences between
  adapters are defects; a shared contract test suite runs against both.
- **PL/SQL** enforces ledger integrity inside Oracle (balanced-entry check,
  posting procedure, balance function) as a second line of defence, not as
  a hiding place for untestable business rules. See data-model §5.

## 3. Key flows

### 3.1 Internal transfer (slice 1)

```mermaid
sequenceDiagram
    actor C as Customer (Lily Luu)
    participant R as Bottle route
    participant S as Transfer service
    participant DB as Repository / Oracle
    participant L as Audit + logs
    C->>R: POST /api/transfers (Idempotency-Key, correlation ID)
    R->>R: authenticate, authorise, shape-validate
    R->>S: create_internal_transfer(cmd)
    S->>DB: look up idempotency key
    alt replay, same body
        DB-->>S: original transfer
        S-->>R: 200 original transfer (no new postings)
    else key reused, different body
        S-->>R: 409 IDEMPOTENCY_CONFLICT
    else new
        S->>DB: load accounts, check states/limits/available balance
        S->>DB: BEGIN; insert transfer + journal entry + 2 postings + audit; COMMIT
        Note over DB: constraint: postings sum to zero<br/>or the transaction fails
        S->>L: structured log (metadata only)
        S-->>R: 201 transfer with posting references
    end
    R-->>C: JSON response, correlation ID echoed
```

### 3.2 External SEPA-style transfer (slice 2)

```mermaid
sequenceDiagram
    actor C as Customer
    participant S as Transfer service
    participant DB as Ledger
    participant B as Batch / simulator
    participant MX as MXscope
    C->>S: initiate external transfer (creditor IBAN, SLEV)
    S->>S: validate IBAN, limits, cut-off, funds
    S->>DB: state=queued; debit debtor, credit SEPA suspense
    B->>S: end-of-day run: render pacs.008-shaped XML
    S->>MX: validate against SEPA profile (offline/CI seam)
    MX-->>S: valid / findings with rule IDs
    B->>S: simulate settlement (pacs.002-shaped status)
    alt settled
        S->>DB: clear suspense; state=settled
    else returned (e.g. AC04)
        S->>DB: reversing entries referencing original; state=returned
    end
```

The "simulator" is explicit: there is no clearing system. Settlement and
returns are driven by a documented simulation hook so negative paths are
testable, exactly as BankApiScope's SCA hook works.

### 3.3 Statement generation (slice 2)

Read-only flow: derive opening balance from postings before the period,
list postings in value-date/sequence order with running balance, derive
closing balance, assert the balance equation (LIL-FR-25) before rendering
HTML or camt.053-flavoured XML. If the equation fails, that is a sev-1 bug
in a real bank; here it fails loudly in tests and logs, never renders a
quietly wrong statement.

## 4. Data flow and trust boundaries

- Browser/API → routes: untrusted input. Shape validation, size limits,
  authn/z, CSRF protection on cookie-authenticated writes.
- Routes → service: typed commands, actor + role + correlation ID attached.
  The service re-checks authorisation-relevant rules (account ownership,
  role) rather than trusting the route.
- Service → repository: parameterised queries only. Money as integer minor
  units; currency explicit.
- Anything leaving the system (XML exports, logs, API responses) is
  minimised: no secrets, no full credentials, synthetic data only anyway.
- Redis holds sessions/rate-limit state only. Losing Redis loses sessions,
  never money or audit history.

## 5. Balances, caching, and where truth lives

Truth is the postings table (ADR 0002). Derived balances are computed by
query (Oracle: PL/SQL function / view; demo: equivalent SQL). If display
performance ever needs a cached balance, it will be a rebuildable
materialisation with a reconciliation job (LIL-FR-13) proving cache =
derivation, and the cache will never be read for transfer authorisation
decisions. At portfolio scale this is expected to be unnecessary; the rule
exists so nobody adds it casually.

## 6. Deployment shapes

### 6.1 Development (Docker)

`docker compose` brings up the app, Oracle XE and Redis. This is the
reference environment: if it does not work here, it does not work. Oracle
XE images are heavy; that cost is accepted for the target stack and
documented, with the SQLite adapter available for quick UI-only work —
labelled as such in the UI footer when active, so nobody mistakes demo
behaviour for target behaviour.

### 6.2 Production shape (documented, not claimed)

Apache + mod_wsgi serving the Bottle app, Oracle as the database, Redis for
sessions, structured logs shipped as JSON lines, TLS terminated at Apache,
secrets from environment, database user with least privilege (application
user cannot update/delete postings or audit rows; PL/SQL packages own the
write paths). This shape is documented and, where feasible, exercised in
Docker; Lilium makes no availability or scale claims (requirements §7).

### 6.3 Sushi Labs demo (honest adapter)

The public demo joins Sushi Labs (free-tier hosting) as the flagship
project. Oracle cannot run there, so the demo uses the SQLite adapter
behind the same repository interface, seeded synthetic data, and a
documented reset. The demo page states plainly: fictional bank, synthetic
data, SQLite demo adapter, Oracle is the target. See ADR 0003.

## 7. Integration points with sibling tools

| Sibling | Integration | Slice |
| --- | --- | --- |
| MXscope | Lilium renders pain.001/pacs.008-shaped payment XML and camt.053-flavoured statements; CI validates them with MXscope and fails on findings. MXscope rule IDs appear in test names where relevant. | 2 |
| BankApiScope | Same fictional bank and persona (Lily Luu, BIC `LILMDEFFXXX`). Open Banking module (built 28 Dec 2026) exposes consent/AIS/PIS over Lilium's ledger; BankApiScope's client drives it over HTTP via the `/v1` aliases. | OB module |
| QAlytics | CI emits JUnit XML + traceability CSV mapping `LIL-FR-*` to tests; QAlytics produces the release gate. A NOT READY gate blocks tagging a slice release. | 1 |

## 8. Trade-offs, stated plainly

- **Bottle over a batteries-included framework**: more hand-written plumbing
  (sessions, CSRF, validation), in exchange for seeing every moving part —
  the right trade for a systems-analysis portfolio, the wrong trade for a
  startup shipping fast. Accepted knowingly.
- **Oracle over Postgres**: heavier dev setup and no free hosted option,
  in exchange for PL/SQL and enterprise-core realism that matches the
  target roles. Contained by the adapter boundary (ADR 0003).
- **Server-rendered Jinja2 over an SPA**: less flashy, far simpler auth and
  accessibility story, and the API still exists for BankApiScope-style
  clients. The portfolio design system carries the visual quality.
- **Derived balances over a balance column**: marginally more query work,
  in exchange for auditability and reconciliation meaning anything at all
  (ADR 0002).
- **Simulation hooks over fake integrations**: settlement/SCA simulation is
  labelled simulation. Pretending to integrate with a scheme would be
  dishonest and would teach the wrong lessons.

Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

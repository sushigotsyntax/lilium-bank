# Lilium Bank

A fictional universal bank — retail and business — designed requirements-first as an enterprise banking platform and engineering lab.

> **Status:** foundation stage. Architecture and requirements come before code; modules land in vertical slices, each with tests, structured logging and documented decisions. Synthetic data only — no real customers, accounts or money.

## Why this exists

Lilium Bank is where banking domain knowledge meets deliberate engineering: business requirements modelled properly, then implemented with the unglamorous parts real banks run on — audit trails, correlation IDs, database integrity, batch processing and observability.

## Stack (decided)

Python · Bottle · Jinja2 · HTML/CSS/JS · Apache + mod_wsgi · Oracle Database + PL/SQL · Redis · REST APIs · Docker · COBOL · structured JSON logging

## Scope

- **Core banking** — accounts, ledger, deposits/withdrawals, transaction validation and reporting, including a COBOL batch component for account/transaction file processing.
- **Payments** — payment initiation and processing flows, modelled end to end (see also [MXscope](https://sushi-labs.onrender.com/mxscope) for ISO 20022 message validation).
- **Open Banking** — AIS/PIS-style APIs with consent, SCA and authentication flows.
- **Compliance & observability** — audit trails, correlation IDs, structured logs, error handling that explains itself.

API test automation for these interfaces lives in the companion **FinAPI** repository (Python/Pytest: functional, negative, schema, authentication and database validation).

## Engineering principles

- Requirements first, database first — schema and integrity before screens.
- Modular architecture with documented decisions (ADRs), not framework sprawl.
- Meaningful tests over coverage theatre; realistic business scenarios and edge cases.
- Security and auditability designed in, not bolted on.

## Related work

- [QAlytics](https://sushi-labs.onrender.com/qalytics) — test-evidence analytics with an explainable release-readiness gate.
- [MXscope](https://sushi-labs.onrender.com/mxscope) — ISO 20022 validator with rulebook provenance.
- [Portfolio](https://sushigotsyntax.github.io/aka-sushi/) — case studies and knowledge map.

*By Manvi Singh, aka Sushi — Technical Systems Analyst specialising in Banking, Payments & FinTech.*

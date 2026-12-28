# ADR 0001 — Decided stack

Status: accepted (28 Dec 2026). Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

## Context

Lilium Bank is a portfolio and learning project for a Technical Systems
Analyst direction in banking/payments/FinTech. The stack was chosen by the
product owner before implementation and is deliberately enterprise- and
legacy-flavoured, because that is what core banking actually runs on.

## Decision

Python, Bottle, Jinja2, HTML/CSS/JavaScript, Apache + mod_wsgi,
Oracle Database + PL/SQL, Redis, REST APIs, Docker, structured JSON
logging. The stack is not casually replaceable; changing a layer
requires a superseding ADR with trade-offs stated. Sequencing,
however, is flexible: vertical slices first, heavyweight pieces
(Apache/mod_wsgi shape) when their slice arrives.

Amendment, 28 Dec 2026: COBOL was removed from the decided stack by
Manvi's decision. The EOD batch is Python-native (ADR 0007); no
legacy-language module is planned.

## Consequences

- Bottle means hand-written plumbing (sessions, CSRF, validation). Accepted:
  seeing every moving part is the learning point.
- Oracle means heavyweight local dev (Docker XE) and no free hosted demo
  database. Contained by ADR 0003's adapter boundary.
- Server-rendered Jinja2 keeps auth/accessibility simple; the REST API
  still serves programmatic clients.
- Redis is ephemeral state only (sessions, rate limits), never money truth.

# ADR 0003 — Oracle-first, with an honest SQLite demo adapter

Status: accepted (28 Dec 2026). Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

## Context

Oracle + PL/SQL is the decided target database (ADR 0001). The public demo
joins Sushi Labs on free-tier hosting, where Oracle cannot run. Options:
no public demo, a demo that quietly uses a different database and pretends
otherwise, or a labelled adapter.

## Decision

Oracle is the target. Persistence sits behind a repository interface with
two adapters: Oracle (reference) and SQLite (demo only). Business rules
live in the service layer, dialect-free (LIL-NFR-09). A shared contract
test suite runs against both adapters; behavioural divergence is a defect.
The demo UI and health endpoint state plainly that the demo uses the
SQLite adapter with synthetic, resettable data, and that Oracle is the
target. Demo constraints must not dictate core design (requirements A5).

## Consequences

- Two adapters to maintain; contained by keeping the repository surface
  small and the contract suite shared.
- PL/SQL-only integrity features need SQLite equivalents (triggers) so the
  demo cannot teach wrong behaviour.
- Reviewers can run the real stack in Docker and the demo in a browser,
  and can see exactly where the two differ — which is itself a
  systems-analysis artefact.

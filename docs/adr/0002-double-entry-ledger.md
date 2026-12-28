# ADR 0002 — Double-entry ledger, derived balances

Status: accepted (28 Dec 2026). Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

## Context

The simplest account model — a mutable `balance` column updated per
transfer — destroys auditability: no history, no reconciliation, no way to
explain a number. Real core banking is a ledger. Lilium exists to model
that properly (requirements LIL-FR-09–13, BR-01/02/07).

## Decision

Every movement is a journal entry of two or more postings summing to
exactly zero, in integer minor units with explicit currency. Postings are
immutable; corrections are reversing entries referencing the original.
Balances are always derived from postings. Internal accounts (SEPA
suspense, fee income, settlement) live in the same account table so
external payments balance inside the ledger. Integrity is enforced in the
database (PL/SQL posting procedure as the only write path in Oracle;
equivalent trigger in the SQLite demo adapter) as well as in the service
layer. A cached balance, if ever added, must be rebuildable, reconciled
(LIL-FR-13), and never used for authorisation decisions.

## Consequences

- Any balance can be re-derived and explained; statements and trial
  balance are queries, not reports someone maintains.
- Slightly more query work than reading a column; trivial at this scale,
  and the honest place to learn indexing/materialisation later.
- Seed/opening money also enters via journal entries, so the books balance
  from the first row.
- Follow-up decision in slice 1: exact Oracle enforcement mechanism
  (procedure-only writes with revoked inserts vs compound trigger),
  recorded as an amendment to this ADR.

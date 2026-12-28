# ADR 0004 — Idempotency and append-only audit

Status: accepted (28 Dec 2026). Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

## Context

Money-moving requests get retried: double-clicks, network timeouts, batch
reruns. Without idempotency, a retry is a second payment. Separately, a
bank that cannot answer "who did what, when, and under which request" has
no audit trail worth the name (LIL-NFR-02/04). BankApiScope already
demonstrates both patterns; Lilium adopts them as core requirements.

## Decision

- All money-moving POSTs require a client-supplied `Idempotency-Key`,
  scoped per actor, stored with a hash of the request body and the created
  resource ID, with a documented expiry. Same key + same body replays the
  original response; same key + different body is `409
  IDEMPOTENCY_CONFLICT`.
- Every state-changing operation writes an append-only audit record:
  actor, action, entity, before/after state, timestamp, correlation ID.
  The application database user has no update/delete grant on audit or
  posting tables.
- Correlation IDs propagate HTTP → service → database → logs → audit, and
  are echoed to clients and searchable by ops/auditor roles.

## Consequences

- Clients must generate keys; the web UI does so per form render, so a
  double-submit is a replay, not a duplicate payment.
- Audit storage grows monotonically; at portfolio scale this is a feature
  (history), and retention/archival is a documented later concern, not a
  reason to mutate records.
- Negative-path tests for replay/conflict are mandatory in every slice
  that adds a money-moving endpoint.

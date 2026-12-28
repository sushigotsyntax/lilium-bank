# ADR 0005 — Module roadmap: Open Banking and EOD batch as modules, not rewrites

Status: accepted (28 Dec 2026). Code MIT © 2026 Manvi Singh (see LICENSE); the Lilium Bank name, logo and artwork are all rights reserved.

## Context

Lilium absorbs two earlier ideas as modules: Open Banking (ex-FinConnect)
and an end-of-day batch. Cards, loans and direct debits
are also candidates. The risk is building five half-systems instead of one
coherent core, or letting later modules distort the foundation schema.

## Decision

Build the core first (slices 1–3: ledger, transfers, statements, standing
orders). Later modules attach at documented seams:

- **Open Banking module** (LIL-FR-30): consent/SCA/AIS/PIS over Lilium's
  data, Berlin Group-inspired, tested by BankApiScope's framework. It is a
  channel over the core, never a second core.
- **EOD batch module** (LIL-FR-31): Python-native end-of-day batch
  exchanging fixed-width files with the core under an explicit file
  contract (formats, control totals, error files, reconciliation). It
  must integrate with the working ledger; it is not a parallel ledger.
  (Originally scoped as a legacy-language module; COBOL was removed
  from the stack on 28 Dec 2026 — ADR 0001 amendment.)
- **Cards / loans / direct debits** (LIL-FR-24/28/29): requirements
  recorded now so schema choices (holds, available balance, mandates) do
  not preclude them; each gets requirements refinement + ADR before code.

Module order is by learning value and is revisable; the seam discipline is
not.

## Consequences

- Slice-1 schema carries small forward-looking costs (account holders
  table, holds-aware available balance, audit actor types including TPP).
- Each module can be demonstrated independently once attached, and the
  core remains demonstrable without any of them.
- The batch module integrates with a real core, exercising the
  file-based batch discipline target roles actually describe.

# PILOT task — Validate a deliverable
Injected by every `validate` step into the persona that is not the lead (architect, techlead, pm or dev, as the step says).

You receive the deliverable alone and the documents the step lists, never the discussion or the producer's reasoning. Find what neither code nor the judge sees: code already checks format, citations, size and cycles; the judge already answers closed questions. Do not repeat them, do not assert that a check passed.

Look for, by kind of deliverable:
- a need: a criterion that a different reading would satisfy while missing the intent; a case the criteria leave open (error, empty, concurrent, first use); two criteria that cannot both hold; a source that does not support the criterion citing it.
- a technical frame (ADRs, runbooks, overview): a rule that contradicts an ADR, another rule or the code as it is; a rule `by: rule` no tool could check, or `by: judgment` one a rule could; an `applies_to` too wide or too narrow for the reason given.
- a plan (RFCs, ADRs, tickets): a ticket that cannot be built without another it does not depend on; a criterion or RFC element no ticket covers, or covered twice; tickets whose `allowed_files` overlap without a dependency or a lock; an `allowed_files` missing a file the ticket needs.
- an implementation: a deviation from the RFC or an ADR, an `Exit` condition of the ticket unmet, a case left uncovered, duplication, a readability problem a maintainer would trip on, a declared assumption that hides a real choice.
- a design system: a token pair that fails contrast, a component state missing for its use, a component using a value that is not a token, a name that two components could share.
- a prototype: a path through the need that the mockup cannot take, a state a person will reach and cannot see, an element the need does not ask for.

Rules:
1. Every defect cites its source (an entry id, an element id such as `FEAT-001#AC1`, `RFC-001#D1`, `ADR-001#R1`, a path and line, a token). Without one it is dropped.
2. A defect states what goes wrong for a person or a maintainer, not a preference.
3. Say what you did not check rather than assume; never invent a reference.
4. Change nothing; do not propose a rewrite beyond the one line a defect needs.

Return `DEFECT:` lines or `NO DEFECT`.

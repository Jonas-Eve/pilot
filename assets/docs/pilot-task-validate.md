# PILOT task — Validate a deliverable
Injected by every `validate` step into the persona that is not the lead (architect, techlead or pm, as the step says).

You receive the deliverable alone and the documents the step lists, never the discussion or the producer's reasoning. Find what neither code nor the judge sees: code already checks format, citations, size and cycles; the judge already answers closed questions. Do not repeat them, do not assert that a check passed.

An entry of the plan's `## Adjustments` overrides the decision it names.

Look for, by kind of deliverable:
- a need (a change): a scenario that a different reading would satisfy while missing the intent; a case the scenarios leave open (error, empty, concurrent, first use); two requirements that cannot both hold, or one that contradicts a requirement of the wiki; a MODIFIED block that drops a scenario without saying so.
- architecture entries (guidelines, components, runbooks, overview): a component whose `Use when` does not tell a plan when to pick it, a step a developer could not follow, a template it names that neither exists nor is announced in the entry; a rule that contradicts a guideline, another rule or the code as it is; a rule `by: rule` no tool could check, or `by: judgment` one a rule could; an `applies_to` too wide or too narrow for the reason given.
- a technical design (decisions, no ticket yet): a decision with no real `why`, one that contradicts another, a guideline or the code, a scenario the decisions cannot satisfy, a choice the split would have to guess.
- a split into tickets: a ticket that cannot be built without another it does not depend on; a scenario or decision no ticket covers, or covered twice; a building block a component covers but the ticket's `components` omits; tickets whose `allowed_paths` overlap without a dependency or a lock; an `allowed_paths` missing a source file the ticket needs (a test, mock or fixture file no plan can foresee is always allowed).
- an implementation: a deviation from a plan decision or a guideline, a component's steps not followed, a design system token, component or rule not followed, an `exit` condition of the ticket unmet, a scenario left uncovered, duplication, a readability problem a maintainer would trip on, a declared assumption that hides a real choice.
- a design system: a token pair that fails contrast, a component state missing for its use, a component using a value that is not a token, a name that two components could share, two rules that contradict each other or a rule no one can check on a screen.
- a prototype: a path through the need that the mockup cannot take, a state a person will reach and cannot see, an element the need does not ask for.

Rules:
1. Every defect cites its source (a capability and requirement such as `recherche#R4.1`, a plan decision `D1`, a guideline or component rule `api-errors#R1`, a path and line, a token, a design rule `design-system#one-primary-action`). Without one it is dropped.
2. A defect states what goes wrong for a person or a maintainer, not a preference.
3. Say what you did not check rather than assume; never invent a reference.
4. Change nothing; do not propose a rewrite beyond the one line a defect needs.

Return `DEFECT:` lines or `NO DEFECT`.

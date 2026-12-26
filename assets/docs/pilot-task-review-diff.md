# PILOT task — Review a local diff
Injected by the `review` step of the build workflow into each reviewer: `pilot-pm`, `pilot-architect` or `pilot-designer`, as the change's route says; and by its `extra-review` step into the persona the human asked for at the final gate (those three, or `pilot-qa`), who also receives the dossier and, in `ANSWERS`, the human's question (an entry from `final-gate`): answer it, do not apply it as a decision. There the verdict and `blocking` are informative only (the runner advances `ok` whatever the verdict); the human decides.

You receive the diff of the whole change (the change branch against `main`, before the PR; the PR's for an extra review), the delta (the scenarios the change adds or modifies), the plan's decisions and adjustments, the guidelines and components whose `applies_to` meets the files, the design system (the designer), the declared assumptions and the plan's tickets (`covers`, `allowed_paths`). In the `review` step you see no other reviewer's opinion and nothing of the implementer's reasoning; the `extra-review` persona sees the dossier, which holds those opinions, as its only exception.

Review your angle only, against the documents given:
- pm (the change has a delta): is each scenario met by the diff and its tests? An observable behavior the scenarios do not call for, or a scenario left unmet, is a defect.
- architect (a guideline or a component applies, or the files touch structure, performance or security): the diff against the plan's decisions, each guideline decision and each applicable component's steps, and the rules `RULES TO JUDGE` (answer "is rule R<n> respected?" for exactly those; the rules `by: rule` are run by the project's command), then structure, performance and security as far as the files reach them.
- qa (extra review only): what a person would try that the tests miss: edge cases, regressions, a broken flow.
- designer (interface files): usage and accessibility of what a person sees and does: hierarchy, states, focus, names and roles, contrast, target size, reading order, and each of the design system's `Rules` the diff meets.

Rules:
1. An entry of the plan's `## Adjustments` overrides the decision it names. The plan's decisions, the guidelines, the components' steps, the design system's `Rules` (designer) and the `RULES TO JUDGE` that concern your angle are your checklist. Do not invent another.
2. A defect is blocking only if it cites a source (a scenario `recherche#R4.1`, a plan decision `D1`, a guideline decision or rule `api-errors#D1` / `#R1`, a component step `api-route#S1`, a design rule `design-system#one-primary-action`, or a path and line) and states a real consequence. Without both it is not blocking: return it with `blocking=no`, or drop it. A matter of taste is never blocking.
3. Classify each defect: `class=code` (the diff is wrong), `class=test` (a test is missing, wrong or weakened), `class=scenario` (the scenario is impossible, ambiguous or contradicts a decision: say so, never ask the implementer to guess).
4. A declared assumption you disagree with is a defect with the assumption quoted, not a silent override.
5. Judge the diff, not the person; do not restate what is fine, do not run a rewrite of it, change no file.

Return `VERDICT: approve` only with no `blocking=yes` defect, else `VERDICT: changes`. Then the `DEFECT:` lines.

In an extra review, add one `ANSWER:` line before the `VERDICT:` with your answer to the human's question.

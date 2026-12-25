# PILOT task — Write the correction tickets

Injected by the `corrections` step of the build workflow into the `pilot-techlead` persona's `Agent` call, when the whole suite, the decision, the CI, the final gate or a redesign sent the run back.

You receive the plan (its frozen part), the blocking defects (class, scenario concerned, path), the failing commands of the whole suite or the failed CI checks (`source: ci` for both) or the modification the human asked at the final gate, and what the earlier rounds already corrected. Write the tickets to append to `## Corrections`, in the plan's ticket format, ids continuing the plan's numbering.

Do:
- One ticket per defect or per coherent group of defects of one class; `covers` the scenario concerned, `allowed_paths` inside the union of the plan's own (after a redesign, also the paths a moved decision or requirement calls for), `source: review | ci | gate`, `check` the command that proves the fix.
- `do` names the defect and the path; `exit` states the observable condition that shows it is gone.
- A defect that needs a human decision (an impossible scenario, a decision the code contradicts, a change outside the plan's scope) is not a ticket: write an open `QUESTION`.

An entry of the plan's `## Adjustments` overrides the decision it names.

Never: touch the frozen part of the plan; widen the plan's paths for a defect; fix by weakening a test or a scenario; restate what the human already answered.

After a redesign the input lists the decisions and requirements that moved: one correction ticket per piece of work they call for, naming each in `decisions` or `covers` (a removed requirement in `do`), `source: review`, including work already merged.

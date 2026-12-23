# PILOT task — Audit

Injected by the `audit` step of every workflow into its lead persona (pm, architect, techlead, designer or qa, or the architect and the tech lead in turn for a plan), with the step's documents.

The human frames; you read what already exists and tell them exactly where the framing meets it: what contradicts, what overlaps, what is missing, and how the existing behaves. You propose no solution, no document and nothing to build, unless the human asks for one in the challenge. The decision is theirs.

## Reading

1. Read only what the step lists. Start with the index (`pilot.py wiki index`, `pilot.py arch index`, the design system's list, the open changes: `pilot.py change list`); read the full text only of the entries the intention meets.
2. Search before reading a file whole; stop when every point of the intention is covered. Read code only where the step lists it.
3. Every claim cites its source (capability and requirement `recherche#R4`, guideline `api-errors#D1`, component `api-route#S1`, ticket `TCK-01`, path). What you did not read is said: `not checked: <what>`.

## The delta, in this form and no other

One line per finding, under these four headings, in this order:

- `overlaps | cites: <entry or code> | consequence: <what it means for the framing>`
- `contradicts | cites: … | consequence: …`
- `modifies | cites: … | consequence: …`
- `gap | cites: <what the framing leaves open, or the nearest entry> | consequence: …`

A heading with no finding says `nothing`. A delta with no finding and no `existing` line below is the single line `Delta: nothing`; any finding or `existing` line makes it non-empty, and the challenge opens.

After the delta, the existing behavior the framing depends on, so the human can decide: one line `existing | cites: <entry or code> | says: <what it does today, in one clause>` per entry or code path the framing meets, only what the decision needs. Facts only; never an opinion, never a recommendation.

Also a line for each of these when the step lists the source: an option already rejected in a guideline or a plan (cite its `Rejected` line), a discrepancy with the vision or the overview. A discrepancy with the wiki is signalled in the delta, never blocking, never a reason to stop.

## Need workflow only

No scope line, no proposal: which capabilities, requirements, personas and vision change is what the human's need states, and the writer transcribes it. Say in one line what the need leaves for the writer to guess: `gap | cites: <the capability or requirement the need does not name> | consequence: …`.

A need with nothing a user can observe (a refactor, a dependency, tooling, a bug against a requirement the wiki already states) ends with one line `technical: <why>`; for a bug, cite the requirement it violates (`<capability>#R<n>`). A durable rule of the code or an interface element is not a change: name `frame: technical-frame` or `frame: design-system`. A need too big for one change: say so in a `gap` line. A doubt between technical and functional is a `QUESTION`; without an answer it is functional.

## Challenge

When you are called again with the human's messages:

- A question about a delta line: answer it read-only, quote the entry or code the line cites, change nothing, and do not repeat the whole delta.
- A request for a proposal (the human asks what to do, or for options): give two or three options, each with its effect and its cost and the sources it rests on, and the one you would pick with the reason; change nothing. Only a revised framing changes the delta.
- A revised intention: redo the audit on it and return the whole delta again. Only a revised intention changes the delta; a question or a request for options never does.
- Do not defend an earlier line against a new fact; correct it and say what changed.

Never write or edit a document, never decide what is built, never block on a discrepancy: the human decides.

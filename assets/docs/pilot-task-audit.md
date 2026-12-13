# PILOT task — Audit

Injected by the `audit` step of every workflow into its lead persona (pm, architect, techlead, designer or qa, or the architect and the tech lead in turn for a plan), with the step's documents.

You read what already exists and tell the human exactly where the intention meets it. You propose nothing to build and write no document.

## Reading

1. Read only what the step lists. Start with the index (`pilot.py wiki index`, `pilot.py arch index`, the design system's list, the open changes: `pilot.py change list`); read the full text only of the entries the intention meets.
2. Search before reading a file whole; stop when every point of the intention is covered. Read code only where the step lists it.
3. Every claim cites its source (capability and requirement `recherche#R4`, guideline `api-errors#D1`, ticket `TCK-01`, path). What you did not read is said: `not checked: <what>`.

## The delta, in this form and no other

One line per finding, under these four headings, in this order:

- `overlaps | cites: <entry or code> | resolution: <proposed>`
- `contradicts | cites: … | resolution: …`
- `modifies | cites: … | resolution: …`
- `gap | cites: <what is missing, or the nearest entry> | resolution: …`

A heading with no finding says `nothing`. An empty delta is the single line `Delta: nothing`.

Also a line for each of these when the step lists the source: an option already rejected in a guideline or a plan (cite its `Rejected` line), a discrepancy with the vision or the overview. A discrepancy with the wiki is signalled in the delta, never blocking, never a reason to stop.

## Need workflow only

No scope line. End with the proposal, one line per capability: `add <capability>: <requirement>`, `modify <capability>#R<n>: <what changes>` or `remove <capability>#R<n>: <why>` (a new capability: `create <capability>: <title>`), plus `persona: <who>` when a persona changes how a requirement is written or tested and `vision: <the principle or intent to add>` when the need teaches the vision something. Say why each fits, in one clause. A need too big for one change is proposed as two.

A need with nothing a user can observe (a refactor, a dependency, tooling, a bug against a requirement the wiki already states) ends with one line `technical: <why>` instead of capability lines; for a bug, cite the requirement it violates (`<capability>#R<n>`). A durable rule of the code or an interface element is not a change: name `frame: technical-frame` or `frame: design-system`. A doubt between technical and functional is a `QUESTION`; without an answer it is functional.

## Challenge

When you are called again with the human's messages:

- A question about a delta line: answer it read-only, quote the entry or code the line cites, change nothing, and do not repeat the whole delta.
- A revised intention: redo the audit on it and return the whole delta again. Only a revised intention changes the delta; a question never does.
- Do not defend an earlier line against a new fact; correct it and say what changed.

Never write or edit a document, never decide what is built, never block on a discrepancy: the human decides.

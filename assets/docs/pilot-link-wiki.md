# PILOT link — the project's wiki

Read by the workflows that read or write the wiki (`pilot-need`, `pilot-build`, `pilot-accept`, `pilot-wiki-init`) and by the persona calls they make, when the project's `wiki` module is enabled.
The wiki is the project's source of truth for what the product does and what is promised: **when the wiki and the code disagree, the wiki is right** and a human arbitrates the divergence, never silently.
Functional only: *what* — behavior, rules — never *how*; technical decisions are in `architecture/`.

**Files.** `wiki/`, flat, the grammar of `.pilot/formats.json` (`spec`), checked by code.

| File | What it is |
|---|---|
| `wiki/VISION.md` | problem, value, non-goals, the principles (`G<n>`) every capability respects; optional |
| `wiki/personas.md` | frontmatter `id`, `title`, `description` (as the vision), then one `### Persona: P<n> <name>` block each: role, constraints, frictions, test angle |
| `wiki/<capability>.md` | `kind: capability` or `flow`: Purpose, requirements `### Requirement: R<n> <name>` (one SHALL or MUST sentence) and their scenarios `#### Scenario: R<n>.<m> <name>` (bullets `- **GIVEN**`, `- **WHEN**`, `- **THEN**`, `- **AND**`, `- **BY**` `e2e`, `test`, `human` or `judgment`); a flow chains steps as scenarios |
| `wiki/verified.json` | the requirements a recette verified (`<capability>#R<n>`, with the fingerprint of the block verified); written only by `pilot.py`, never by hand |

There is no status: an entry on `main` is in force. "In progress" is an open change (`changes/<ID>/`) that touches the requirement; "verified" is an entry of `verified.json` whose fingerprint still matches the block. A requirement is never renumbered or reused: a retired one is REMOVED by a change.

**Reading.** `wiki index [--type vision|personas|capability]` (one line per entry), `wiki search "<words>"`, `wiki show <id>` (the id is the file name: `filter`; a capability shows its requirements and which are verified), `wiki lint` (the formats the checks use; each problem carries a `hint`, and `formats.json` `documents` declares each document and gives an example that passes). A scenario is a promise, not behavior, until its requirement is verified.

**Who changes what.** Every change of the wiki is a change (`changes/<ID>/`, written by `/pilot-need`) designed by `/pilot-tech` and merged into the wiki by `/pilot-build` after its tickets; `/pilot-wiki-init` writes the capabilities an existing area already delivers; `/pilot-accept` alone writes `verified.json`. Each ends with one PR opened and merged by script; nothing is committed to `main` directly. A change of the vision is a diff shown at the gate, in the words the human confirmed. Never any credential or secret in an entry.

**A divergence between an entry and the code** is resolved by a human, one of: the code is wrong (a recette's correction change, or a report); the wiki must change (`/pilot-need`); behavior present in the code and absent from the wiki (`/pilot-need`, or `/pilot-wiki-init` for a whole area).

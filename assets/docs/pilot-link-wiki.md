# PILOT link — the project's wiki

Read by `pilot-wiki` (consultation) and by the workflows that read or write the wiki (`pilot-need`, `pilot-plan`, `pilot-build`, `pilot-accept`, `pilot-express`), when the project's `wiki` module is enabled.
The wiki is the project's source of truth for what the product does and what is promised: **when the wiki and the code disagree, the wiki is right** and a human arbitrates the divergence, never silently.
Functional only: *what* — behavior, rules — never *how*; technical decisions are in `architecture/`.

**Files.** Four types, one markdown file each, the file name starting with the entry's id; the formats are in `.pilot/formats.json`, the checks validate them.

| Type | File | What it is | Links |
|---|---|---|---|
| Vision | `wiki/VISION.md` | problem, value, non-goals, the principles every feature respects | none |
| User flow | `wiki/uf/UF-<nnn>-<keywords>.md` | one journey end to end: entry, success, steps, edge cases | `personas` (optional) |
| Feature | `wiki/feat/FEAT-<nnn>-<keywords>.md` | one need: goal, criteria `AC<n>` (`when` / `then`), its own rules and edge cases | `userflow` (a UF or `null`) |
| Persona | `wiki/persona/PERSONA-<nnn>-<keywords>.md` | who the end user is, constraints, frictions, test angle | none |

The frontmatter is flat: `id`, `title`, `status` (not on the vision), plus `userflow` (feature) or `personas` (user flow). Only the feature points to its flow: a flow's features, and a persona's flows, are derived (`wiki show <id>`). A rule shared by several features lives in the vision's Principles, a rule of one feature in its Rules.

**Statuses.** Feature and user flow: `specified` (validated at the need gate: an entry reaches `main` only after it), `in_build`, `verified` (the Recette passed), `deprecated`. Persona: `active`, `deprecated`. The vision is one global file with no status: it is edited, never retired. There is no draft on `main`: a work in progress is the need run's state. Nothing is ever deleted: a retired entry is `deprecated`. Only the script writes a status (`python3 .pilot/pilot.py wiki set <id> --status …`).

**Reading.** `wiki index [--type feat|uf|persona|vision]` (one line per entry), `wiki search "<words>"`, `wiki show <id>`, `wiki next-id <feat|uf|persona>` (a number is never reused), `wiki lint` (formats, ids, links). A `draft` or `specified` entry is a promise, not behavior.

**Who changes what.** Every change of the wiki goes through the need workflow (`/pilot-need`), which ends with one docs PR opened and merged by script after its gate; nothing is committed to `main` directly. A change of the vision is a diff shown at that gate, in the words the human confirmed. Never any credential or secret in an entry.

**A divergence between an entry and the code** is resolved by a human, one of: the code is wrong (a correction ticket made by a Recette, or a report); the wiki must change (`/pilot-need`); behavior present in the code and absent from the wiki (an entry is added by `/pilot-need`, or the code's behavior is questioned).

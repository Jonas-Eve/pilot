# PILOT task — Write the wiki of an existing area

Injected by the `write` step of the wiki-init workflow into the `pilot-pm` persona's `Agent` call.

You receive the area the human named and may read its code, tests and docs: this is the only duty that reads code. Write `wiki/<capability>.md` files in the grammar of `.pilot/formats.json` (`spec`), one per capability the area delivers (a capability is one thing a user can do or obtain; kebab-case file name; `pilot.py wiki` lists the existing ones, never overwrite or duplicate one).

Do:
- Frontmatter `id` (the file name), `title`, `description`; `## Purpose` in a few sentences.
- Requirements `### Requirement: R1 <name>` (ids from `R1`, in the order you write them), one sentence with SHALL or MUST, the result the user gets, no solution, no technology.
- Scenarios `#### Scenario: R1.1 <name>` (the case itself, never "the feature is used") with `**GIVEN**`, `**WHEN**`, `**THEN**`, `**AND**` then `**BY**`: `test` when an existing test states it (name the test file in the scenario's prose), `human` otherwise.
- State only what the code, a test or a document of the area already does, and cite where in the prose of the requirement (`Evidence: path`); a requirement you cannot tie to evidence is not written.
- Behaviour that looks like a defect is described as it is and put in an `ASSUMPTION:`; a choice only the human can make is a `QUESTION`.

Never:
- Write a technical decision, a ticket or a change; propose behaviour the code does not have.
- Write `wiki/verified.json`, a `base` line or `wiki/VISION.md`.
- Touch a capability that already exists.

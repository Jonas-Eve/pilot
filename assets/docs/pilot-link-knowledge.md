# PILOT link — reading the project's knowledge

Read by every agent a workflow step gives a knowledge bundle to, when the `wiki` or the `architecture` module is enabled, and by whoever answers a question about the product or its construction. The bundles are `wiki/` (what the product does) and
`architecture/` (how it is built and why, with the design system `design/design-system.md`); the commands are the same for both, `python3 .pilot/pilot.py wiki …` or
`python3 .pilot/pilot.py arch …` (`<b>` below). Their format and rules are `.pilot/pilot-link-wiki.md` and
`.pilot/pilot-link-architecture.md`.

**An entry says what it holds in its frontmatter:** `description`, one sentence (what it states or decides, not its title again), which `index` and `search` return, so a reader chooses from them without opening the file.

**Both bundles are small and flat**: read them with `<b> index [--type …]`, `<b> search "<words>"` and `<b> show <id>`. Never list the folders or open files to carry whole entries into a prompt: go from the index to the few entries that bear on the task. Runbooks are read on demand.

**What you read.** Where the bundle is silent, say it is not covered; do not fill the gap from the code, and cite the path of what you rely on. When the bundle and the code disagree, the bundle is right and a human arbitrates, except the overview of `architecture/` (it states what the code is, so either may be wrong, and a human arbitrates the same way). A requirement not in `wiki/verified.json` is a promise, not behavior.

**What binds, and what to check.** Binding: the wiki's requirements and scenarios (the vision's principles and the personas state no behavior) and the guidelines and components whose `applies_to` meet the work. Check only
when needed and only what bears on the work: the module is on, the work touches something documented, and the entries come from `search` or `index` on the work's own words — never a scan of the bundle.
Stop when no entry bears on it, and say nothing about the ones you did not need. A **contradiction** — a ticket, a plan, an approach or code that would break a binding entry — is never decided by an agent:
put it to the human when one is live, else where the step can ask return an open `QUESTION`, otherwise record an `ASSUMPTION:`, quoting the entry and the contradicting point. Never a silent deviation, never one an agent justifies alone. A deviation the human
authorizes changes the document in the same flow (`/pilot-tech --edit`, `/pilot-need`), so nothing is left contradicting.

**Language.** The text of an entry (title, description, prose) is in the project's language: `language` in `.pilot/state.json`, English when absent (`python3
.pilot/pilot.py module list` prints it). Translate what you write rather than mixing; keys, keywords, ids, file and folder names stay English whatever the language. `search` matches words, not meaning:
write its terms in the project's language whatever language the task is in, and when it returns nothing fall back to `index`.

**Shapes you can rely on.** `index` and `search` rows carry `id`, `type`, `title`, `description`, `path` (`kind` when the entry has one, `search` also
`score`); `show` returns the entry's fields, its `text` and what it derives (a capability's `requirements`, a guideline's or a component's `rules`, the personas' ids). Fields may be added, never removed.

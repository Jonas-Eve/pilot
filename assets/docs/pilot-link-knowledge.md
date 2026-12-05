# PILOT link — reading the project's knowledge

Read by every agent a workflow step gives a knowledge bundle to, and by `pilot-wiki` and `pilot-architecture` (consultation), when the
`wiki` or the `architecture` module is enabled. The bundles are `wiki/` (what the product does) and
`architecture/` (how it is built and why); the commands are the same for both, `python3 .pilot/pilot.py wiki …` or
`python3 .pilot/pilot.py arch …` (`<b>` below). Their format and rules are `.pilot/pilot-link-wiki.md` and
`.pilot/pilot-link-architecture.md`.

**The wiki is small and flat**: read it with `wiki index [--type feat|uf|persona|vision]`, `wiki search "<words>"` and `wiki show <id>` (`.pilot/pilot-link-wiki.md`); the steps below are for `architecture/`.

**Read through the commands, never through the files.** Do not list the folders, open files, or carry whole
entries into a prompt: a bundle can be large and its size must not reach your context. Go from the general to the
particular and stop as soon as you have what the task needs:

1. **First look:** `<b> index --depth 1` — the sub-folders, each with its one-sentence description and how many
   entries it holds, and the entries sitting directly at that level. Descend with `--under <folder>`.
2. **Narrow:** descend into the folder that fits, or `<b> search "<the task's own words>"` — the best entries
   first, each with one line of extract (`--under` restricts it, `--limit` bounds it).
   For `architecture/` in a monorepo, add `--app <name>` (the app of the `apps/<name>/` paths the task touches): you see the
   transversal entries and that app's, never the other apps'.
3. **Open:** `<b> show <id>` only for the few entries that bear on the task. `show` also lists what the entry
   cites (`links`) and what cites it (`backlinks`): follow them instead of searching again.
4. **A listing of what is in force:** `<b> index --active` (history left out; `architecture/` runbooks too, they are read on demand) when you need the rows themselves; add
   `--ticket <n>` for the entries a ticket owns.

**What you read.** Where the bundle is silent, say it is not covered; do not fill the gap from the code. A
`proposed`, `specified` or `provisional` entry is a promise, not behavior; a `superseded` one is history, read only
to follow `supersededBy`. When the bundle and the code disagree, the bundle is right and a human arbitrates, except a reference entry or the overview of `architecture/` (they state what the code is, so either may be wrong, and a human arbitrates the same way).

**What binds, and what to check.** Binding: the `accepted` entries of `architecture/` and the wiki entries that describe a behavior (need entries and user flows; the vision and the personas state no behavior); a `proposed`, `provisional` or `superseded` architecture entry never binds. Check only
when needed and only what bears on the work: the module is on, the work touches something documented, and the entries come from `search`, `describe` or `index --ticket` on the work's own words — never a scan of the bundle.
Stop when no entry bears on it, and say nothing about the ones you did not need. A **contradiction** — a ticket, a plan, an approach or code that would break a binding entry — is never decided by an agent:
put it to the human when one is live, else where the step can ask return a `QUESTION:`, otherwise record an `ASSUMPTION:`, quoting the entry and the contradicting point. Never a silent deviation, never one an agent justifies alone. A deviation the human
authorizes changes the document in the same flow (an ADR that supersedes, `/pilot-technical-frame --edit`, `/pilot-need`), so nothing is left contradicting.

**Language.** The text of an entry (title, description, prose) is in the project's language: `language` in `.pilot/state.json`, English when absent (`python3
.pilot/pilot.py module list` prints it). Translate what you write rather than mixing; keys, statuses, ids, file and folder names stay English whatever the language. `lint` warns about an
entry clearly written in English or French when the project's language is the other one. `search` matches words, not meaning:
write its terms in the project's language whatever language the task is in, and when it returns nothing fall back to `index --depth 1`.

**Shapes you can rely on.** `index` and `search` rows carry `id`, `path`, `description`, `status` (`search` also
`score` and `snippet`); `index --depth 1` returns `folders` (`path`, `description`, `entries`) and `entries`; `show`
returns the entry's fields, its `text`, `links`, `backlinks` and `external`. Fields may be added, never removed.

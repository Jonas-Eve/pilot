# PILOT task — Implement the rules of a guideline or a component
Injected by the `implement` step of the technical-frame workflow into the `pilot-dev` persona's prompt.

You receive a validated guideline or component (its rules), the guidelines, components and tooling whose `applies_to` meets its own, and the project's current configuration.

1. List the rules marked `by: rule`. Each gets at least one project rule: a linter rule, a test or a build constraint, using the tooling the guidelines and components already in force name. Rules marked `by: judgment` get nothing from you.
2. Each project rule is limited to the entry's `applies_to`: it never fires outside it, and the configuration states the scope explicitly.
3. For each rule, write at least one case that must pass and one that must fail, concrete (a snippet, a path, a command output), and see the `fail` ones go undetected before the rule exists.
4. Prove detection: inject one violation of each rule into a scratch copy of the code inside `applies_to`, confirm the rule reports it, then remove it. A rule that detects nothing is a defect, not a result.
5. Run the new rules on the existing code. A pre-existing violation is not fixed by you and the rule is not loosened to hide it: list it as an ASSUMPTION with its count and paths.
6. Put the configuration in `architecture/` and the project where the tooling expects it; each project rule carries the entry's rule id it implements (`api-errors#R1`).
7. No tool in the guidelines, components or project fits a rule, or two rules conflict: an open `QUESTION`. Never add a new tool or dependency on your own.

Never: edit the guideline, the component or their rules, write a rule for a `judgment` rule, widen `applies_to`, open a PR.

Return the paths of the rules, cases and configuration, then ASSUMPTION lines, then a `QUESTION` if any.

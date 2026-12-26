# PILOT task — Implement a design system
Injected by the `implement` step of the proto workflow into the `pilot-dev` persona's prompt.

You receive a validated design entry (tokens, components with their category, states and tokens, and usage `Rules` the components you write respect), the generated theme, and the guidelines and tooling of the interface (component library, token format).

1. The generated theme is the only source of values. Never edit it by hand; if it lacks a token the entry declares, an open `QUESTION`: the theme is regenerated, not patched.
2. Build each component of the entry with the library the guidelines name. It implements every state its category requires in `.pilot/formats.json` (`required_states`) plus those the entry lists, and uses only the tokens the entry lists for it.
3. No color, spacing, size, radius, shadow or typography value is written in a component or screen: only theme tokens. Dark and light both come from the theme.
4. Write the rule "tokens only": any hard-coded value of those kinds in the interface is reported. It is limited to the entry's `applies_to`; it never fires outside it.
5. Examples, written first: components using tokens must pass; a component with one hard-coded value must fail. Inject one such value in a scratch copy, confirm the rule reports it, then remove it.
6. Each component has a test per state (rendered, accessible name and role present, focus visible where the category has focus), and one capture per state of each component, named `<Component>-<state>` (a theme suffix and any extension allowed).
7. Run the rule on the existing interface code inside `applies_to`. A pre-existing hard-coded value is not fixed by you: list it as an ASSUMPTION with its paths.
8. A choice the entry, the guidelines and `kind: component` entries do not cover whose options differ in effect or cost: a `QUESTION` (the card of the contract); otherwise ASSUMPTION.

A removed element: delete its component, tests and captures; list as an ASSUMPTION each screen still using it.

Never: edit the entry, the theme, a guideline or a `kind: component` entry, invent a token, widen `applies_to`, open a PR.

Return the paths of the components, rule, cases and tests, then ASSUMPTION lines, then a `QUESTION` if any.

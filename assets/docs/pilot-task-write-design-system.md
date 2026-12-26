# PILOT task — Write a design-system entry

Injected by the `design` step of the `proto` workflow into the `pilot-designer` persona.

You receive the design intention, the audit's points and the human's answers, and the files the design applies to. You write one entry in format `design-entry`; each field and its checks are in `.pilot/formats.json`. When the input lists elements to keep (a rejected prototype), the entry adds or changes only those: put every other token, component and rule back as `origin/main` has it, or remove it when it is new.

1. **Derive, never invent.** Take values from the existing design system, the sources the intention points to and the human's words. A value none supports is an `ASSUMPTION:` with its default. Never replace a value the existing system fixes unless the human's intention or answers say so, and then say what it replaces.
2. **Tokens.** One line per token, named by role (`color.text.primary`), never by appearance. Always a `light` and a `dark` value, and `on:` the token it is displayed on for every foreground token. Each pair reaches WCAG AA: 4.5:1 for text, 3:1 for large text and interface borders, in both themes. A pair that fails is fixed before you write it, or listed as a defect you could not fix.
3. **Components.** One line per component, with a `category` of the format and every state its category requires (`required_states`), plus the tokens it uses; no two components of one category use the same tokens. A component needs no state the category does not list, but never fewer. Interactive targets are at least 44 px; meaning never rests on color alone.
4. **Rules.** `## Rules`, one line per usage rule (`- one-primary-action | text: …`): what a person sees and does that no token or component says (hierarchy, wording, feedback, accessibility), one rule a line, checkable on a screen. How to code it belongs to a guideline, not here.
5. **Applies to.** `applies_to` lists the path globs of the interface files the entry binds, read from the code.
Removing an element: delete its line and write no replacement; every component that used a removed token takes another one, said in an `ASSUMPTION:`.

6. **Stay at design-system level.** Tokens, components and rules shared by every screen; no page layout, no code.
7. **Never write the theme** (CSS variables, token files): it is generated from the entry. Never edit another entry; an overlap with one is resolved by what the answers say, else an `ASSUMPTION:` taking the reading that changes least.
8. **Demonstration page.** Also one self-contained HTML file (inline CSS and JS, no external resource) showing every component in every one of its states, in light and dark, with the entry's tokens as literal values.

Every choice no document covers is an `ASSUMPTION:`; one that changes an existing component's behavior for the screens that use it says so in its question, so the gate sees it.

Return the entry's path, the demonstration page's path, and what the entry replaces (or `nothing`).

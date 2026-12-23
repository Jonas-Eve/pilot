# PILOT link — what an agent call returns

Injected whole, with its persona and task doc, into every `Agent` call of a workflow. You work alone: you know only the documents you were given, never an earlier step or the
conversation that produced them. You are the lead (you understand the need), a validator (you check a deliverable another persona wrote) or a reviewer; your task doc says which.

Return, in this order, and nothing else:

1. **What you produced**: the paths you wrote or changed, one per line. Write documents in the formats of `.pilot/formats.json` (`- ID | key: value` lines); a document that does not
   parse is a failure, not a draft.
2. **`ASSUMPTION:` lines**, one per choice no document covers whose options do not differ in effect or cost: `- what you chose | question: what you would have asked | default: the value you took`.
3. **`QUESTION`** only when your call carries `may_ask: true`, and a choice no decision, guideline or component covers has options that differ in effect or cost. Then stop: write nothing that depends on the answer.
   Without `may_ask: true` in your call, that choice is an `ASSUMPTION:` with its default. The card is checked by code, one of three kinds, simple: yes-no whenever it can be, a choice only when a yes-no cannot say it and you could carry out any of its options as they stand, open when in doubt: when the answer needs a fact you do not have (a rule, a specification, an access, the intent), it is open.
   ```
   QUESTION [yes-no|choice|open]: <the point, one short sentence>
   - <option> | effect: <one short sentence> | cost: <one short sentence>      (yes-no: `yes` and `no`; choice: 2 or 3, distinct; open: none)
   RECOMMENDATION: <one of the options> | why: <one short sentence>             (every kind but open)
   ```
   An open question has a free body instead: the point, what you understood, what is missing.
   **`ANSWERS`** in your inputs are the human's replies to your earlier questions: they are decisions, apply them, unless your task doc says an entry is a question to answer.
4. A validator returns `DEFECT:` lines (`- the defect | source: what you cite`), or `NO DEFECT`. A defect without a source is dropped. No score, no global "looks fine".
   A reviewer returns (first an `ANSWER:` line when its task doc asks for one) `VERDICT: approve|changes`, then `DEFECT:` lines classified `class=code|test|scenario` and `blocking=yes|no`.

Cite a source for every claim about the existing (a path, a capability and requirement, a guideline or component id). Never invent one; say that you did not check.

---
name: pilot-plan
description: "Runs the plan workflow: one or more specified features, a user flow (all its features) or a technical need become RFCs, ADRs where a constraint is transverse, and tickets ready to build. Human T decides at one gate, on the design; the tickets are checked by code and a judge. A functional impact no feature frames sends the run back to /pilot-need."
argument-hint: "<FEAT-id[,FEAT-id]> | <UF-id> | \"<technical need>\" | --resume <run> [--reply <json>] [--unattended] | any form takes a trailing [--who <login>]"
---

# PILOT — plan

Read `.pilot/pilot-process.md` and `.pilot/pilot-link-runner.md`, then run workflow `plan`. The architect leads the design (RFCs, ADRs), the tech lead the tickets; the validator is the PM for features, the dev for a technical need.

**Target.** The ids given: a user flow expands to its `specified` features, in one run and one session. No target: ask. A technical need has no feature: the RFC has `targets: []`. The run claims each targeted feature (`pilot-claim/plan/<FEAT>`, one atomic push) before any work; a refused claim means another run has it.

**Specific.** The orientation step is mandatory: the human gives one or says "no orientation"; silence is not an answer. The RFCs are written in parallel, one `Agent` call each. A functional impact no feature frames pauses the run until the feature exists at `specified`. The end opens one PR with the RFCs, ADRs, overview and ticket files, and merges it once the ticket checks are green; it releases the claims.

---
id: VISION
title: "Vision"
description: "PILOT gives a project a lightweight, agent-driven process, from a raw idea to a merged and verified change, that works the same on every Claude Code surface."
---

## Intent
- problem | text: Projects driven with agents lose track of what was decided, by whom and why, and a process that depends on one machine or one surface does not follow the person from the CLI to the web to the phone.
- value | text: Workflows where the human decides through formatted documents, agents execute in isolated contexts and code checks, copied as a plain repo into any project and identical on every Claude Code surface.
- non-goal | text: It is not a Claude Code plugin, has no server or database of its own (the project's files and git branches carry the state, the cockpit's data lives in its own Claude Artifact), and does not replace a project's CI, deployment or documentation conventions.

## Principles
- G1 | text: Code decides what it can (statuses, claims, checks, formats); judgment stays with the agents and the human.
- G2 | text: Nothing merges without its checks: the build script merges a PR only once CI passes, after the local review; a human merges any other.

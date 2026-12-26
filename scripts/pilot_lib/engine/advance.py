"""Advancing a run: the step after a result, its waits and holds, answers, replies, notes and the events it emits."""
import json
import os
import re
from pilot_lib import checks as pilot_checks
from .shell import Refused, step_following, trim_problems
from .config import HUMAN_WAITS, now_iso
from . import shell


CONDITION_DATA = ("entries", "entry", "executant")  # the run data a coded `only_if` also gets as its arguments

class AdvanceMixin:
    def run_advance(self, number, result, note=None, question=None, problems=None, override=None):
        """The next step after the current one, decided by the workflow's data: ok, skip, loop (a human revised: back to the
        step that audits), fail (a check, judge or validator: back to the producer, twice at most, then the gate or a wait),
        reject:<label> (a gate sends the work back where its label says) or blocked (the agent step's `ask` is open: the run
        waits for `run answer`; only a step that carries `ask`; its `question` is a `QUESTION [yes-no|open]` card checked by code (the problem only),
        refused `bad-question` twice per step, the next malformed one kept as an open question). A human-optional step opened only by `blocked` is skipped here.
        `problems` (with `fail`: the failing check's, judge's or validator's, `code: message`) are kept, truncated, in the escalation
        when the loops are spent; `failures` there is the retries spent (`loops`) plus the failure that escalated.
        `override` (a non-empty reason, with `ok`) is a human advancing past a recorded failing outcome of a check or judge; it is kept in the history with who and when."""
        cid, record = self._run_to_write(number)
        wf = self._wf(record["workflow"])
        steps = wf["steps"]
        index = self._step_index(record, steps)
        cur = steps[index]
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        if record.get("question"):
            raise Refused({"ok": False, "reason": "question-open", "run": number, "question": record["question"],
                           "hint": "`pilot.py run answer` records the human's answer first"})
        refused = record.get("question_refused")  # cleared only by a non-blocked advance from the step: a run that ends keeps it, and is over
        if result != "blocked" and refused and refused.pop(cur["id"], None) is not None and not refused:
            record.pop("question_refused")  # the step was left without a question: its count of refused cards starts over
        if result == "blocked":
            if not cur.get("ask"):
                raise Refused({"ok": False, "reason": "no-ask-here", "step": cur["id"],
                               "hint": "this step cannot ask: record an assumption with `run note --assumption` and go on"})
            if not (question or "").strip():
                raise Refused({"ok": False, "reason": "question-required", "step": cur["id"]})
            question = pilot_checks.question_from(question)
            card, card_problems = pilot_checks.parse_question(question)
            refused = record.setdefault("question_refused", {})
            if card_problems:
                tries = refused.get(cur["id"], 0) + 1
                if tries <= pilot_checks.QUESTION_RETRIES:  # a third malformed card goes through as an open question: no agent loops on the format
                    refused[cur["id"]] = tries
                    self._run_write(number, cid, record)
                    raise Refused({"ok": False, "reason": "bad-question", "step": cur["id"], "problems": card_problems, "attempt": tries,
                                   "hint": "write the card as `pilot-link-agent-contract.md` says: QUESTION [yes-no|open], the problem only, no option and no recommendation; in doubt, open. "
                                           + ("The next card that fails is kept as an open question." if tries == pilot_checks.QUESTION_RETRIES else "")})
                card = pilot_checks.open_card(question)
            refused.pop(cur["id"], None)
            if not refused:
                record.pop("question_refused")
        if result == "skip" and cur["kind"] != "human-optional":  # the engine skips an `only_if` step itself; only an optional step is the runner's to skip
            raise Refused({"ok": False, "reason": "skip-not-allowed", "step": cur["id"], "kind": cur["kind"],
                           "hint": "only a `human-optional` step is skipped by hand; run the step, or its `only_if` skips it"})
        if result == "ok" and cur.get("needs_data") and not isinstance(record["data"].get(cur["needs_data"]), (str, list) if cur["needs_data"] == "entries" else list):
            raise Refused({"ok": False, "reason": "data-not-noted", "step": cur["id"], "key": cur["needs_data"],
                           "hint": f"`run note <run> --data '{{\"{cur['needs_data']}\": ...}}'` first (a list, `[]` when none; `entries` may be the csv of paths, empty when none)"})
        for key, kept_as in (cur.get("keeps_data") or {}).items() if result == "ok" else ():  # what the step built on stays true when `key` is noted again
            if record["data"].get(key):
                record["data"][kept_as] = record["data"][key]
        if result == "ok" and cur.get("resets_data"):  # what was noted about the step's earlier output no longer holds
            record["data"].pop(cur["resets_data"], None)
        outcome = record.pop("outcome", None)  # what `check`/`judge --run` last recorded: it concerns one step only
        if outcome and outcome.get("step") != cur["id"]:
            outcome = None
        if outcome and not outcome["ok"]:
            if result == "ok" and cur["kind"] in ("check", "judge") and not (override or "").strip():
                raise Refused({"ok": False, "reason": "check-failed", "step": cur["id"], "codes": outcome["codes"],
                               "hint": "the last `--run` outcome of this step failed: `--result fail`, run it again once corrected, or a human's `--override \"<reason>\"`"})
            if result == "fail" and not problems:
                problems = outcome["codes"]
        record["history"].append({"step": cur["id"], "result": result, "at": now_iso(), **({"note": note} if note else {})})
        if (override or "").strip():
            if result != "ok" or not (outcome and not outcome["ok"]):
                raise Refused({"ok": False, "reason": "override-not-needed", "step": cur["id"],
                               "hint": "`--override` goes with `--result ok` after a recorded failing check or judge outcome"})
            record["history"][-1]["override"] = {"reason": override.strip(), "codes": outcome["codes"], "by": self._me()}
        escalated = record["data"].pop("escalated", None)  # a human decided: the failures stay in the history only
        if escalated:
            record["history"][-1]["escalated"] = escalated

        def jump(step_id):
            i = next(i for i, s in enumerate(steps) if s["id"] == step_id)
            if record["data"].get("executant") == "human" and i + 1 < len(steps) and steps[i + 1].get("alt_of") == step_id:
                return i + 1  # a jump back to the AI alternative lands on the human one when the human is the executant
            return i

        if cur["kind"] == "judge" and result in ("ok", "fail"):  # the step that corrects receives what the last failing run of this judge quoted, never an earlier one
            self._drop_judge(record, cur["id"])
            findings = (outcome or {}).get("findings") if result == "fail" else None
            if findings and cur.get("on_fail"):
                to = steps[jump(cur["on_fail"]["to"])]["id"]  # the step the correction really lands on
                record["answers"].append({"step": to, "to": to, "from": cur["id"], "at": now_iso(),
                                          "text": "The judge refused:\n" + "\n".join(f"- {f}" for f in findings)})

        held = None
        if result == "ok" and cur["kind"] == "wait" and cur.get("condition"):  # a coded wait: the engine evaluates it, never the runner
            problems = self._wait_condition(cur, number, record)
            if problems:
                record["history"].pop()
                record["state"] = "waiting"
                held = self._hold(record, cur, problems)
                return self._advance_out(number, cid, record, steps, cur, result, index, held)
        record.pop("wait", None)
        record.pop("awaiting", None)
        record["state"] = "running"
        target = None
        if result in ("ok", "skip"):
            target = step_following(record, steps, index)
            if cur["kind"] == "end":
                record["state"] = "done"
                target = None
        elif result == "blocked":
            record["question"] = {"step": cur["id"], "text": question.strip(), "card": card, "at": now_iso()}
            record["state"] = "waiting-human"
            target = jump(cur["ask"])
        elif result == "loop":
            if not cur.get("loop_to"):
                raise Refused({"ok": False, "reason": "no-loop", "step": cur["id"]})
            target = jump(cur["loop_to"])
        elif result == "fail":
            kept = trim_problems(problems)
            rule = cur.get("on_fail")
            if not rule:
                raise Refused({"ok": False, "reason": "no-on-fail", "step": cur["id"]})
            count = record["loops"].get(cur["id"], 0)
            codes = {p.split(":", 1)[0].strip() for p in kept or []}
            if rule.get("codes") and codes and not codes & set(rule["codes"]):  # nothing `to` can fix: a human's, at once
                record["state"] = "waiting-human"
                record["data"]["escalated"] = {"from": cur["id"], "failures": count + 1, "problems": kept}
            elif count < rule.get("max", 2):
                record["loops"][cur["id"]] = count + 1
                target = jump(rule["to"])
            elif rule.get("then") == "next":  # a judge never blocks: what it still refuses goes with the run to the human's gate
                target = step_following(record, steps, index)
                record["data"].setdefault("judge_notes", {})[cur["id"]] = (outcome or {}).get("findings") or kept or []
            elif rule.get("then") == "gate":
                target = next((i for i in range(index + 1, len(steps)) if steps[i]["kind"] == "human-gate"), None)
                record["data"]["escalated"] = {"from": cur["id"], "failures": count + 1, **({"problems": kept} if kept else {})}
                if target is None:
                    record["state"] = "waiting-human"
            else:
                record["state"] = "waiting-human"
                record["data"]["escalated"] = {"from": cur["id"], "failures": count + 1, **({"problems": kept} if kept else {})}
        elif result.startswith("reject:"):
            label = result.split(":", 1)[1]
            offered = [r for r in cur.get("on_reject", []) if (not r.get("if_data") or record["data"].get(r["if_data"])) and not record["data"].get(r.get("unless_data"))]  # `if_data` / `unless_data`: offered by what the run holds
            rule = next((r for r in offered if r["label"] == label), None)
            if not rule:
                raise Refused({"ok": False, "reason": "unknown-reject", "step": cur["id"],
                               "expected": [r["label"] for r in offered]})
            if rule.get("note") and not (note or "").strip():
                raise Refused({"ok": False, "reason": "note-required", "step": cur["id"], "label": label,
                               "hint": "`--note` carries the human's remark to the step it returns to"})
            target = jump(rule["to"])
            record["data"].update(rule.get("set") or {})
            if (note or "").strip():  # the human's remark goes with the work, to the step it returns to
                kept = [a for a in record.get("answers", []) if (a.get("to"), a.get("from")) != (rule["to"], cur["id"])]  # the latest remark replaces the earlier one for the same return
                record["answers"] = kept + [{"step": rule["to"], "to": rule["to"], "from": cur["id"], "text": note.strip(), "at": now_iso()}]
        else:
            raise Refused({"ok": False, "reason": "unknown-result", "expected": ["ok", "skip", "loop", "fail", "blocked", "reject:<label>"]})
        if record["state"] == "running" and target is not None:
            passed = len(record["history"])
            target, problems = self._pass_waits(number, record, steps, target)
            if result == "fail" and (record["data"].get("escalated") or {}).get("from") == cur["id"] \
                    and (target is None or target >= len(steps) or steps[target]["kind"] != "human-gate"):  # no gate opened: the run must not go on past the failure
                del record["history"][passed:]
                record["state"], target = "waiting-human", None
            elif problems:
                held = self._hold(record, steps[target], problems)
        if target is not None and target >= len(steps):
            record["state"], target = "done", None
        if target is not None:
            record["step"] = steps[target]["id"]
            self._enter(record, steps[target])
            if record.get("question"):
                record["awaiting"] = {"kind": "question", "step": record["step"]}
        return self._advance_out(number, cid, record, steps, cur, result, target, held)

    def _advance_out(self, number, cid, record, steps, cur, result, target, held=None):
        """Write the run after an advance (session, checkpoint) and build the call's answer."""
        if held is not None:  # `target` is the index of the wait step the run holds at
            target = next(i for i, s in enumerate(steps) if s["id"] == held["step"])
            record["step"] = held["step"]
        self._touch(record)
        checkpoint = self._run_write(number, cid, record, cur["id"])
        out = {"ok": True, "run": number, "from": cur["id"], "state": record["state"], "loops": record["loops"],
               "checkpoint": checkpoint, "event": self._run_event(number, record, "advance:" + result)}
        if held is not None:
            out["waiting"] = held
        elif record["state"] == "running" and target is not None:
            out["step"] = self.step_out(record, steps[target])
        elif (record.get("awaiting") or {}).get("kind") in HUMAN_WAITS.values() and target is not None:  # a human step: the run waits there
            out["step"] = self.step_out(record, steps[target])
            out["waiting"] = dict(record["awaiting"])
        if record["state"] == "waiting-human" and not (record.get("awaiting") or {}).get("kind") in HUMAN_WAITS.values():
            if record.get("question"):
                out["question"] = record["question"]
                out["step"] = self.step_view(steps[target])
                out["waiting"] = {"kind": "question", "step": record["step"], "from": cur["id"], "text": record["question"]["text"]}
            else:
                out["escalated"] = record["data"].get("escalated")
                out["waiting"] = {"kind": "escalation", "from": cur["id"], **(record["data"].get("escalated") or {})}
        return out

    def run_ask(self, number, question):
        """A `build` or `ticket` run puts a technical adjustment to the human at whatever step it is (`plan adjust` needs the answer): the run waits, then goes on
        where it was. The card is checked as any question's."""
        cid, record = self._run_to_write(number)
        if record["workflow"] not in ("build", "ticket"):
            raise Refused({"ok": False, "reason": "not-a-build-run", "run": number})
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        if record.get("question"):
            raise Refused({"ok": False, "reason": "question-open", "run": number, "question": record["question"]})
        question = pilot_checks.question_from(question or "")
        card, problems = pilot_checks.parse_question(question)
        if problems:
            raise Refused({"ok": False, "reason": "bad-question", "run": number, "problems": problems, "hint": "QUESTION [yes-no|open], the problem only"})
        record["question"] = {"step": record["step"], "text": question.strip(), "card": card, "at": now_iso(), "adjust": True,
                              "back": {"state": record["state"], "awaiting": record.get("awaiting")}}
        record["state"], record["awaiting"] = "waiting-human", {"kind": "question", "step": record["step"]}
        self._touch(record)
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "question": record["question"], "event": self._run_event(number, record, "advance:blocked")}

    def run_answer(self, number, text):
        """The human's answer to the open question: kept in the run's `answers`, the question cleared and its signal removed,
        the run `answered` at the step the ask step loops to (the one that asked), which receives the answers. The answerer does
        not own the run: only `answered_by` is recorded; the live session that asked goes on (its next advance makes the run
        `running` again), else `run resume` does."""
        cid, record = self._run_to_write(number)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        question = record.get("question")
        if not question:
            raise Refused({"ok": False, "reason": "no-question", "run": number})
        if not (text or "").strip():
            raise Refused({"ok": False, "reason": "text-required"})
        if question.get("adjust"):  # asked by `run ask`: the run goes on at the step it was
            record["answers"] = record.get("answers", []) + [{"step": question["step"], "to": question["step"], "question": question["text"],
                                                               "answer": text.strip(), "at": now_iso(), "adjust": True}]
            record["history"].append({"step": question["step"], "result": "answer", "at": now_iso()})
            back = question["back"]
            del record["question"]
            record["state"] = back["state"]
            record.pop("awaiting", None)
            if back.get("awaiting"):
                record["awaiting"] = back["awaiting"]
            self._touch(record)
            self._run_write(number, cid, record)
            return {"ok": True, "run": number, "state": record["state"], "adjust": True, "event": self._run_event(number, record, "answer")}
        steps = self._wf(record["workflow"])["steps"]
        ask = steps[self._step_index(record, steps)]
        target = steps[self._step_index(record, steps, ask.get("loop_to") or question["step"])]
        record["answers"] = record.get("answers", []) + [{"step": question["step"], "to": target["id"], "question": question["text"],
                                                           "answer": text.strip(), "at": now_iso()}]
        record["history"].append({"step": ask["id"], "result": "answer", "at": now_iso()})
        del record["question"]
        record.pop("awaiting", None)
        if target.get("alt_of"):
            record["data"]["executant"] = "human"  # the AI executant asked: the human takes over
        record["state"], record["step"] = "answered", target["id"]
        session = record.get("session")
        if not session:  # a run recorded before sessions existed
            session = record["session"] = {"kind": "unknown", "who": None, "id": None, "url": None, "started": None,
                                           "state": "waiting"}
        session["answered_by"] = {"who": self._me(), "at": now_iso()}
        self._run_write(number, cid, record)
        return {"ok": True, "run": number, "state": "answered", "step": self.step_out(record, target),
                "event": self._run_event(number, record, "answer")}

    def run_reply(self, number, step, wait_id, choice, text=None):
        """A human's decision, recorded in one call (from the cockpit's prefilled link): `step` and `wait_id` (`self.wait_id`) are those of the wait
        the human saw, refused `stale-reply` when the run has moved since, even back to the same step. A question: `choice` is an option's label of its card, `other` (with `text`) or,
        for an open question, `answer` (with `text`): it goes through `run answer`. A gate: `choice` is a `result` of its card (`ok`, `reject:<label>`;
        `text` is the remark, required where the card says so): it goes through `run advance`. Any other wait is decided in a session."""
        _cid, record = self._run_comment(number)
        if record["state"] == "done":
            raise Refused({"ok": False, "reason": "run-done", "run": number})
        awaiting = self.awaiting(record)
        if not awaiting:
            raise Refused({"ok": False, "reason": "not-waiting", "run": number, "state": record["state"]})
        if awaiting["step"] != step or self.wait_id(record) != str(wait_id):
            raise Refused({"ok": False, "reason": "stale-reply", "run": number, "step": step, "awaiting": awaiting,
                           "hint": "the run is not where the reply was written: show `run resume`'s `ask_human` and ask again"})
        text = (text or "").strip()
        if awaiting["kind"] == "question":
            card = record["question"].get("card") or {"kind": "open"}
            if card["kind"] == "open":
                expected = ["answer"]
            else:
                expected = [o["label"] for o in card["options"]] + ["other"]
            if choice not in expected:
                raise Refused({"ok": False, "reason": "bad-choice", "run": number, "expected": expected})
            if not text and choice in ("answer", "other"):
                raise Refused({"ok": False, "reason": "text-required", "run": number})
            answer = text if choice in ("answer", "other") else choice + (f" — {text}" if text else "")
            return self.run_answer(number, answer)
        if awaiting["kind"] == "gate":
            card = self.gate_card(record, self._wf(record["workflow"])["steps"])
            choices = {c["result"]: c for c in (card or {}).get("choices", [])}
            if choice not in choices:
                raise Refused({"ok": False, "reason": "bad-choice", "run": number, "expected": list(choices)})
            if choices[choice]["note"] and not text:
                raise Refused({"ok": False, "reason": "note-required", "run": number, "choice": choice})
            return self.run_advance(number, choice, note=text or None)
        raise Refused({"ok": False, "reason": "reply-unsupported", "run": number, "kind": awaiting["kind"],
                       "hint": "an escalation, an input or a discussion is decided in a session: `run resume`"})

    def run_note(self, number, assumption=None, data=None):
        """Record an assumption (with its default, shown at the gate) or a value the later steps need (e.g. the executant).
        A `dossier` string noted at build's `report` step is checked (`bad-dossier` twice, then kept and shown unchecked)."""
        if data is not None and not isinstance(data, dict):
            raise Refused({"ok": False, "reason": "bad-data", "hint": "`--data` is a JSON object"})
        if "gate" in (data or {}):
            raise Refused({"ok": False, "reason": "gate-fixed-at-start", "hint": "`run start build --data '{\"gate\": ...}'` is the only way: a run does not waive its own gate"})
        cid, record = self._run_to_write(number)
        if isinstance((data or {}).get("dossier"), str) and record.get("step") == "report":
            _sections, problems = pilot_checks.parse_dossier(data["dossier"])
            tries = (record.get("dossier_refused") or 0) + 1
            if problems and tries <= pilot_checks.DOSSIER_RETRIES:  # the third malformed dossier is kept, shown unchecked: no agent loops on the format
                record["dossier_refused"] = tries
                self._run_write(number, cid, record)
                raise Refused({"ok": False, "reason": "bad-dossier", "problems": problems, "attempt": tries,
                               "hint": "write the dossier under the headings of `pilot-task-write-dossier.md`: " + ", ".join(pilot_checks.DOSSIER_SECTIONS)})
            record.pop("dossier_refused", None)
        turn = {}
        if isinstance((data or {}).get("turn"), str) and record.get("step") in ("audit", "challenge"):
            ask, problems = pilot_checks.parse_turn(data["turn"], record["step"] == "audit" and "turn" not in record["data"])
            tries = (record.get("turn_refused") or 0) + 1
            if problems and tries <= pilot_checks.TURN_RETRIES:
                record["turn_refused"] = tries
                self._run_write(number, cid, record)
                raise Refused({"ok": False, "reason": "bad-turn", "problems": problems, "attempt": tries,
                               "hint": "write the turn as `pilot-task-audit.md` says: the points, then one `ASK:` line"})
            record.pop("turn_refused", None)
            if problems:  # still malformed: the first question found, shown as unchecked
                found = re.findall(r"(?m)^\s*ASK\s*:\s*(.+)$", data["turn"])
                ask = found[0].strip() if found else data["turn"].strip()[:pilot_checks.QUESTION_OPEN_MAX]
                turn = {"ask": None if ask.lower().rstrip(".") == "none" else ask, "unchecked": True}
            else:
                turn = {"ask": ask}
        if record.get("step") in ("audit", "challenge"):  # every turn and reply is kept: the writer's input is the whole exchange
            said = [{"auditor": data["turn"]}] if isinstance((data or {}).get("turn"), str) else []
            said += [{"human": data["reply"]}] if isinstance((data or {}).get("reply"), str) else []
            if said:
                data = {**{k: v for k, v in data.items() if k != "reply"}, "discussion": (record["data"].get("discussion") or []) + said}
        for a in ([assumption] if isinstance(assumption, str) else assumption or []):
            record["assumptions"].append(a)
        record["data"].update(data or {})
        self._touch(record)
        checkpoint = self._run_write(number, cid, record)
        return {"ok": True, "run": number, "assumptions": len(record["assumptions"]), "data": record["data"], **turn, "checkpoint": checkpoint}

    def run_outcome(self, number, ident, ok, codes, findings=None):
        """Record on run `number` the outcome of check or judge `ident` when it is the CURRENT step's (`ok`, the first problem `codes`):
        `run advance` then refuses `ok` after a failure (`check-failed`) and `fail` takes the codes as problems. Returns the record or None."""
        cid, record = self._run_to_write(number)
        step = next((x for x in self._wf(record["workflow"])["steps"] if x["id"] == record["step"]), None)
        if not step or ident not in (step.get("check"), step.get("judge")) or record["state"] == "done":
            return None
        record["outcome"] = {"step": step["id"], "id": ident, "ok": bool(ok), "codes": [str(c)[:60] for c in codes][:self.OUTCOME_CODES],
                             **({"findings": findings[:self.OUTCOME_CODES]} if findings and not ok else {})}
        self._write_file(number, record)
        return record["outcome"]

    OUTCOME_CODES = 8

    def _run_event(self, number, record, action):
        event = {"kind": "run", "run": number, "workflow": record["workflow"], "step": record["step"], "state": record["state"],
                 "loops": record["loops"], "action": action, "by": self._me(), "at": now_iso()}
        if record.get("target"):
            event["target"] = record["target"]
        if record.get("question"):
            event["question"] = record["question"]["text"]  # the open question the run waits on, shown by the dashboard
            if record["question"].get("card"):
                event["card"] = record["question"]["card"]
        gate = self.gate_of(number, record, (self.wfs.get(record["workflow"]) or {}).get("steps"))  # a run on a workflow no longer shipped still ends and parks
        if gate:
            event["card"] = gate
        cid = re.match(r"CHG-\d+", str((record.get("target") or [""])[0]))
        cid = cid.group(0) if cid else record.get("change") or self._new_change(record)
        if cid:  # the change the run works on: the cockpit's changes and tickets are the latest of these rows
            if os.path.isdir(os.path.join("changes", cid)):
                fresh = action == "start" or action == "end" or record["state"] in ("waiting-human", "waiting")  # where the ticket states move: read them fresh, elsewhere from the refs already here
                if fresh:
                    shell.fetch_coordination_refs()
                event["change"] = {k: v for k, v in self.change_row(cid).items() if fresh or k != "touched"}  # `touched` only where fresh: it is the heavy part of the row
            elif record["workflow"] == "build" and action == "end":
                event["change"] = {"id": cid, "gone": True}  # the build ended and the change left `changes/`: merged. Another checkout that merely lacks the folder says nothing
        if record.get("branch"):
            event["branch"] = record["branch"]  # where the run's work in progress is parked
        if (record.get("data") or {}).get("escalated"):
            event["escalated"] = record["data"]["escalated"]  # a check, judge or validator out of loops: the run waits for a human
        if record.get("result"):
            event["result"] = record["result"]  # a finished run's outcome (a prototype's accepted or rejected), shown by the dashboard
        if record.get("wait"):
            event["reason"] = record["wait"]["reason"]  # a coded wait condition not met yet
        if record["state"] == "waiting-human":
            event["wait_id"] = self.wait_id(record)  # which wait it is: `run reply` refuses a reply written for another
        if record.get("awaiting"):
            event["awaiting"] = record["awaiting"]  # what the human is asked at a human step: {kind: gate|input|discussion|question, step}
        session = record.get("session")
        if session:  # who is on the run, for the cockpit: never more than these fields
            event["session"] = {k: session.get(k) for k in ("kind", "who", "url", "started")}
            if session.get("answered_by"):
                event["session"]["answered_by"] = session["answered_by"].get("who")
        return event

    def _new_change(self, record):
        """The change a `need` run (or a `tech` request) is writing: a folder of `changes/` this checkout has and origin/main does not. None for any other run, or when origin/main cannot be read."""
        if record["workflow"] not in ("need", "tech"):
            return None
        listed = shell.git("ls-tree", "--name-only", "origin/main", "changes/")
        if listed.returncode:
            return None
        known = {line.rsplit("/", 1)[-1] for line in listed.stdout.split()}
        new = [c for c in pilot_checks.change_dirs(".") if c not in known]
        return new[-1] if new else None

    def _enter(self, record, step):
        """A run that lands on a human step waits for the human there: `waiting-human` and what it awaits (gate, input, discussion).
        A step a `blocked` result opens is the question's wait, set by the caller."""
        kind = HUMAN_WAITS.get(step["kind"])
        if kind and record["state"] == "running":
            record["state"], record["awaiting"] = "waiting-human", {"kind": kind, "step": step["id"]}
        return kind

    def _condition_problems(self, condition, number, record):
        """The problems of a coded condition (none: it holds, or the id is unknown). It reads the working tree, the project's config and
        the ticket of run `number`."""
        return [p for p in self._condition_raw(condition, record)[0] if not p.get("info")]

    def _condition_raw(self, condition, record):
        """(what a coded condition returns, the Ctx it ran in): a gate that opens leaves `ctx.gate_opened` (why)."""
        fn = pilot_checks.CONDITIONS.get(condition)
        target = (record.get("target") or [""])[0]
        data = record.get("data") or {}
        args = {k: data[k] if isinstance(data[k], str) else ",".join(data[k]) if k == "entries" else json.dumps(data[k]) for k in CONDITION_DATA if data.get(k)}
        args.update({"ticket": target, "change": target.split("/")[0] or data.get("change", "")})
        ctx = pilot_checks.Ctx(args, ".", record.get("data"), self, record)
        return (list(fn(ctx)) if fn else []), ctx

    def _wait_condition(self, step, number, record):
        """The problems of a wait step's coded condition (none: met, or the step has no condition). Origin is fetched first: a condition reads `refs/remotes/origin`,
        and a session's clone may predate the merge it waits for."""
        shell.fetch_coordination_refs()
        return self._condition_problems(step.get("condition"), number, record)

    @staticmethod
    def _drop_judge(record, step):
        """Forget what an earlier run of the judge `step` said."""
        record["answers"] = [a for a in record.get("answers", []) if a.get("from") != step]
        (record["data"].get("judge_notes") or {}).pop(step, None)

    def _pass_waits(self, number, record, steps, target):
        """From `target`, pass every wait step whose coded condition is met (recorded in the history) and skip every step whose `only_if`
        condition does not hold; stop at a wait step that is not met. Returns (target, problems): problems is [] when the run goes on."""
        while target is not None and target < len(steps):
            step = steps[target]
            if step["kind"] == "wait" and step.get("condition"):
                problems = self._wait_condition(step, number, record)
                if problems:
                    return target, problems
                entry = {"result": "ok", "auto": step["condition"]}
            elif step.get("only_if"):
                raw, ctx = self._condition_raw(step["only_if"], record)
                if any(not p.get("info") for p in raw):
                    entry = {"result": "skip", "auto": step["only_if"]}
                    if step["kind"] == "judge":  # nothing left to judge: what it refused earlier no longer stands
                        self._drop_judge(record, step["id"])
                else:
                    opened = getattr(ctx, "gate_opened", None)
                    if opened:  # the gate opens: remember why, for its card
                        record.setdefault("data", {}).setdefault("gate_why", {})[step["id"]] = {"mode": opened["mode"], "reasons": list(opened["reasons"])}
                    break
            else:
                break
            record["history"].append({"step": step["id"], "at": now_iso(), **entry})
            target = step_following(record, steps, target)
        return target, []

    def _hold(self, record, step, problems):
        """The run waits for a coded condition: its state, the reason (the first problem's code) and since when."""
        reason = problems[0]["code"]
        since = (record.get("wait") or {}).get("since") if (record.get("wait") or {}).get("condition") == step["condition"] else None
        record["state"] = "waiting"
        keep = {"run": record["wait"]["run"]} if (record.get("wait") or {}).get("run") else {}  # a needs park keeps the run it belongs to
        record["wait"] = {"condition": step["condition"], "reason": reason, "since": since or now_iso(), "checked": now_iso(), **keep}
        return {"kind": "condition", "step": step["id"], "condition": step["condition"], "reason": reason}

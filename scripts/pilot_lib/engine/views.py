"""What a run shows: its steps, its row, the gate card and the documents of a gate."""
import os
import re
from pilot_lib import checks as pilot_checks
from .constants import CARD_DOCS, CARD_DOC_MAX, CARD_FILES, CARD_ITEMS, CARD_ITEM_MAX, CARD_TOUCHES, CARD_TOUCH_MAX, RUN_TEXT_MAX
from .shell import Refused, git, git_out


class ViewsMixin:
    @staticmethod
    def step_view(step):
        """What a runner needs to run one step: no prose, only the fields that decide what to do."""
        keep = ("id", "n", "kind", "title", "actor", "agents", "task", "ask", "check", "judge", "questions", "open_if", "loop_to",
                "alt_of", "on_fail", "on_reject", "condition", "only_if", "jump_only", "in", "out")
        return {**{k: step[k] for k in keep if k in step}, **({"may_ask": True} if step.get("ask") else {})}

    @classmethod
    def step_out(cls, record, step):
        """`step_view` plus the human's answers the step must receive: those to a question it asked, or that were routed to it."""
        view = cls.step_view(step)
        answers = [a for a in record.get("answers", []) if step["id"] in (a["step"], a.get("to"))]
        if answers:
            view["answers"] = answers
        return view

    @staticmethod
    def _step_index(record, steps, step_id=None):
        """The index of the run's recorded step (or `step_id`) in the workflow, `step-removed` when an update took it away."""
        want = step_id or record["step"]
        for i, x in enumerate(steps):
            if x["id"] == want:
                return i
        raise Refused({"ok": False, "reason": "step-removed", "step": want, "workflow": record["workflow"],
                       "hint": "the workflow no longer has this step: `pilot.py run end` this run, then start it again"})

    @staticmethod
    def awaiting(record):
        """What a `waiting-human` run waits for: {kind: question|gate|input|discussion|escalation, step}; None when it does not."""
        if record["state"] != "waiting-human":
            return None
        if record.get("question"):
            return {"kind": "question", "step": record["step"]}
        if record.get("awaiting"):
            return dict(record["awaiting"])
        return {"kind": "escalation", "step": record["step"]}

    @staticmethod
    def wait_id(record):
        """Changes at every advance, answer or end of a step: a reply written for one wait cannot be applied to a later wait at the same step."""
        return str(len(record.get("history") or []))

    @staticmethod
    def changes_card(record):
        """What the run changed, for the human who validates it, by code: the files of the run's last saved commit against the default branch
        (`.pilot/` left out), at most CARD_FILES, each with its status and, for a wiki or architecture entry, its title. None where the commit is not in this clone."""
        commit = record.get("commit")
        if not commit or git("cat-file", "-e", f"{commit}^{{commit}}").returncode:
            return None
        base = next((m for m in (git_out("merge-base", commit, ref) for ref in ("origin/main", "main", "origin/master", "master")) if m), None)
        if not base:
            return None
        listed = git_out("diff", "--name-status", "--no-renames", "-z", base, commit).split("\0")
        rows = [(listed[i], listed[i + 1]) for i in range(0, len(listed) - 1, 2) if not listed[i + 1].startswith(".pilot/")]
        files = []
        for status, path in rows[:CARD_FILES]:
            entry = {"path": path, "status": status[:1]}
            if status[:1] != "D" and path.endswith(".md") and (path.split("/")[0] in ("wiki", "architecture") or path == pilot_checks.DESIGN_FILE):
                front, _body = pilot_checks.split_front(git_out("show", f"{commit}:{path}"))
                title = pilot_checks.front_value(front, "title")
                if title:
                    entry["title"] = str(title)[:CARD_ITEM_MAX]
            files.append(entry)
        return {"total": len(rows), "files": files, "branch": record.get("branch")} if rows else None

    @staticmethod
    def plan_touches(text, commit=None):
        """One line per ticket of a plan: its `allowed_paths`, as written, grouped under the apps of the overview (read from `commit` when given), the app's path
        left out. A pattern not inside one app's folder is the project's."""
        overview = "architecture/OVERVIEW.md"
        if commit:
            shown = git("show", f"{commit}:{overview}")
            apps = pilot_checks.overview_apps_of(pilot_checks.parse_spec(shown.stdout)) if not shown.returncode else {}
        else:
            apps = pilot_checks.overview_apps(".")
        out = []
        for t in pilot_checks.plan_tickets(pilot_checks.parse_spec(text)):
            seen = {}
            for raw in t["paths"]:
                path = re.sub(r"^(\./)+", "", raw.strip().strip("`"))
                inside = [a for a, p in apps.items() if path.startswith(p + "/")]
                app = max(inside, key=lambda a: len(apps[a])) if inside else "project"
                seen.setdefault(app, []).append(path[len(apps[app]) + 1:] if inside else path)
            line = f"{t['id']}: " + ("; ".join(f"{a} ({', '.join(f)})" for a, f in sorted(seen.items())) or "no allowed_paths")
            out.append(line if len(line) <= CARD_TOUCH_MAX else line[:CARD_TOUCH_MAX - 1] + "…")
        return out if len(out) <= CARD_TOUCHES else out[:CARD_TOUCHES] + [f"+{len(out) - CARD_TOUCHES} tickets"]

    @staticmethod
    def gate_documents(record, step):
        """The documents a human validates at a gate, read by code from the run's last saved commit (else the working tree), verbatim: the change and its deltas
        where the step takes a WIKI, the plan where it takes a PLAN. [{path, text, truncated, touches?}] (`touches` on the plan only, `plan_touches`) bounded by CARD_DOC_MAX and CARD_DOCS."""
        kinds = {kind for kind, _what in step.get("in") or []}
        if not kinds & {"WIKI", "PLAN"}:
            return []
        commit = record.get("commit")
        if commit and git("cat-file", "-e", f"{commit}^{{commit}}").returncode:
            commit = None
        if commit:
            names = git_out("ls-tree", "-r", "--name-only", commit, "--", "changes").splitlines()
        else:
            names = sorted(os.path.relpath(os.path.join(d, f), ".").replace(os.sep, "/") for d, _s, fs in os.walk("changes") for f in fs)
        target = (record.get("target") or [""])[0]
        if re.fullmatch(r"CHG-\d+", target):
            ids = [target]
        else:  # a run that works no target (need) writes a change main does not have yet
            on_main = set()
            for ref in ("origin/main", "main", "origin/master", "master"):
                if git("rev-parse", "--verify", "-q", ref).returncode == 0:
                    base = (git_out("merge-base", commit, ref) if commit else "") or ref  # what main had when the run began
                    on_main = set(git_out("ls-tree", "-r", "--name-only", base, "--", "changes").splitlines())
                    break
            ids = sorted({n.split("/")[1] for n in names if n not in on_main and re.fullmatch(r"changes/CHG-\d+/.*", n)})
        out = []
        for cid in ids:
            folder = f"changes/{cid}"
            wanted = (["change.md"] + sorted(n[len(folder) + 1:] for n in names if n.startswith(f"{folder}/specs/") and n.endswith(".md")) if "WIKI" in kinds else []) + (
                ["plan.md"] if "PLAN" in kinds else [])
            for name in wanted:
                path = f"{folder}/{name}"
                if path not in names or len(out) >= CARD_DOCS:
                    continue
                if commit:
                    text = git("show", f"{commit}:{path}").stdout
                else:
                    with open(path, encoding="utf-8") as handle:
                        text = handle.read()
                entry = {"path": path, "text": text[:CARD_DOC_MAX], "truncated": len(text) > CARD_DOC_MAX}
                if name == "plan.md":
                    touches = ViewsMixin.plan_touches(text, commit)  # from the whole plan, so a truncated document still says what every ticket touches
                    if touches:
                        entry["touches"] = touches
                out.append(entry)
        return out

    def gate_of(self, number, record, steps):
        """`gate_card` with the assumptions and technical adjustments of the run and its tickets: what the conversation, the event and the run row show the human."""
        card = self.gate_card(record, steps)
        if card and card["kind"] == "gate":
            found = self.carried(number, record)
            card["assumptions"] = [a[:CARD_ITEM_MAX] for a in found["assumptions"][:CARD_ITEMS]]
            if found["adjustments"]:
                card["adjustments"] = [a[:CARD_ITEM_MAX] for a in found["adjustments"][-CARD_ITEMS:]]
            left = self.judge_notes(number, record)
            if left:
                card["judge"] = [a[:CARD_ITEM_MAX] for a in left[:CARD_ITEMS]]
        return card

    @staticmethod
    def gate_display(card):
        """The gate as the human reads it, in markdown, to print verbatim: the title, why a human decides, what each ticket touches, the documents to validate in full, the assumptions."""
        if card.get("kind") != "gate":
            return None
        out = [f"## {card.get('title') or 'Gate'}"]
        if card.get("why"):
            out += ["", "**Why a human decides**"] + [f"- {t}" for t in card["why"]]
        if card.get("gap"):
            out += ["", "**Missing from, or inconsistent with, the design system**"] + [f"- {g}" for g in card["gap"]]
        for doc in card.get("documents") or []:
            if doc.get("touches"):
                out += ["", "**What each ticket touches**"] + [f"- `{t}`" for t in doc["touches"]]
            out += ["", f"### {doc['path']}" + (" (truncated)" if doc.get("truncated") else ""), "", "````markdown", doc["text"].rstrip("\n"), "````"]
        if card.get("judge"):
            out += ["", "**Left open by the judge**"] + [f"- {j}" for j in card["judge"]]
        if card.get("assumptions"):
            out += ["", "**Assumptions**"] + [f"- {a}" for a in card["assumptions"]]
        if card.get("adjustments"):
            out += ["", "**Technical adjustments**"] + [f"- {a}" for a in card["adjustments"]]
        return "\n".join(out)

    @staticmethod
    def gate_card(record, steps):
        """What a human decides at a gate or after an escalation, bounded for the event and the run row: assembled by code from the run: the dossier (checked by
        `pilot_lib.checks.parse_dossier`), the assumptions and the `gap` elements are what the skill noted. None when the run waits for no gate or escalation."""
        awaiting = ViewsMixin.awaiting(record)
        if not awaiting or awaiting["kind"] not in ("gate", "escalation"):
            return None
        cut = lambda s: str(s or "")[:CARD_ITEM_MAX]
        data = record.get("data") or {}
        if awaiting["kind"] == "escalation":
            escalated = data.get("escalated") or {}
            return {"kind": "escalation", "from": escalated.get("from"), "failures": escalated.get("failures"),
                    "problems": [cut(p) for p in (escalated.get("problems") or [])[:CARD_ITEMS]]}
        step = next((x for x in steps or [] if x["id"] == record.get("step")), None)
        if step is None:  # the workflow is no longer shipped, or the step is gone: no hollow card
            return None
        card = {"kind": "gate", "step": record.get("step"), "title": step.get("title"),
                "choices": [{"result": "ok", "label": step.get("ok_label") or "validate", "note": False}] + [
                    {"result": "reject:" + r["label"], "label": r["label"], "to": r.get("to"), "note": bool(r.get("note"))} for r in step.get("on_reject") or [] if (not r.get("if_data") or data.get(r["if_data"])) and not data.get(r.get("unless_data"))],
                "needs": [cut(": ".join(map(str, n))) for n in (step.get("in") or [])[:CARD_ITEMS]],
                "assumptions": [cut(a) for a in (record.get("assumptions") or [])[:CARD_ITEMS]]}
        if step.get("id") == "gap" and isinstance(data.get("gap"), list) and data["gap"]:  # the gate's subject: no document holds it
            card["gap"] = [cut(g) for g in data["gap"][:CARD_ITEMS]]
        documents = ViewsMixin.gate_documents(record, step)
        if documents:
            card["documents"] = documents  # what the human validates, verbatim: never a session's account of it
        why = (data.get("gate_why") or {}).get(record.get("step"))
        if why:
            card["why"] = [cut(t) for t in pilot_checks.gate_reason_texts(why.get("mode"), why.get("reasons") or [])[:CARD_ITEMS]]  # why a human decides here, from the gate's condition
        overrides = sum(1 for h in record.get("history") or [] if h.get("override"))
        if overrides:
            card["overrides"] = overrides
        escalated = data.get("escalated")
        if escalated:  # a check, judge or validator out of loops with `then: gate`: the human decides at the gate, with what failed
            card["escalated"] = {"from": escalated.get("from"), "failures": escalated.get("failures"),
                                 "problems": [cut(p) for p in (escalated.get("problems") or [])[:CARD_ITEMS]]}
        if data.get("pr") is not None:
            card["pr"] = data["pr"]
        changes = ViewsMixin.changes_card(record)
        if changes:
            card["changes"] = changes
        if data.get("dossier"):
            sections, _problems = pilot_checks.parse_dossier(data["dossier"])
            card["dossier"] = sections if sections else {"unchecked": str(data["dossier"])[:pilot_checks.DOSSIER_SECTION_MAX * 2]}
        return card

    def _run_row(self, number, record, steps=None):
        """A run in progress as the cockpit needs it (compact, never the private session `token`); None for a finished run."""
        if record.get("state") in (None, "done"):
            return None
        cut = lambda s: str(s or "")[:RUN_TEXT_MAX]
        row = {"run": number, "workflow": record.get("workflow"), "step": record.get("step"), "state": record["state"]}
        if record.get("target"):
            row["target"] = record["target"]  # the entries the run works on: the cockpit shows it on their cards
        history = record.get("history") or []
        if history and history[-1].get("at"):
            row["at"] = history[-1]["at"]  # when the run last moved: "waiting since"
        asked = (record.get("question") or {}).get("text")
        awaiting = ViewsMixin.awaiting(record)
        if awaiting:
            row["awaiting"] = {"kind": awaiting["kind"], "step": awaiting["step"], "wait_id": ViewsMixin.wait_id(record)}
            if asked:
                row["awaiting"]["text"] = cut(asked)
        if asked:
            row["question"] = cut(asked)
            if record["question"].get("card"):
                row["card"] = record["question"]["card"]  # the checked card (bounded by the parser): what the cockpit will render as buttons
        gate = self.gate_of(number, record, steps)
        if gate:
            row["card"] = gate  # the gate's or escalation's dossier, assembled by code (bounded): what the cockpit shows the human
        escalated = (record.get("data") or {}).get("escalated")
        if escalated:
            row["escalated"] = {k: escalated[k] for k in ("from", "failures") if k in escalated}
        session = record.get("session")
        if session:
            row["session"] = {k: session.get(k) for k in ("kind", "who", "url", "started")}
        if record.get("branch"):
            row["branch"] = cut(record["branch"])
        if record.get("loops"):
            row["loops"] = record["loops"]
        if record.get("wait"):
            row["reason"] = cut(record["wait"].get("reason"))
        if record.get("parent"):
            row["parent"] = record["parent"]
        if record.get("waits_on"):
            row["waits_on"] = {k: cut(v) for k, v in record["waits_on"].items()}
        return row

    def run_show(self, number):
        _cid, record = self._run_comment(number)
        step = next((s for s in self._wf(record["workflow"])["steps"] if s["id"] == record["step"]), None)
        overrides = [{"step": h["step"], "reason": h["override"]["reason"], "codes": h["override"]["codes"], "at": h["at"]}
                     for h in record.get("history", []) if h.get("override")]
        gate = self.gate_of(number, record, self._wf(record["workflow"])["steps"])
        found = self.carried(number, record)
        return {"ok": True, "run": number, "overrides": overrides, **record, "assumptions": found["assumptions"], **({"adjustments": found["adjustments"]} if found["adjustments"] else {}), **({"card": gate, "display": self.gate_display(gate)} if gate else {}),
                "current": self.step_out(record, step) if step else None}

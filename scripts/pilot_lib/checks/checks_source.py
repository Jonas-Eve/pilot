"""The code checks of the source diff, the spec, the proto and the design system."""
import glob
import json
import os
import re
from .core import DESIGN_FILE, HEX_RE, problem
from .validators import formats, front_value, validate_json, validate_markdown
from .context import BadArg, contrast
from .lexical import screens_without_parcours
from .registry import CHECKS, check, condition
from .grammar import capability_problems, entry_words, filler_scenario_problems, growth_problem, parse_spec, persona_problems, read_spec, spec_formats
from .plan import change_problems, plan_problems
from .docs import fresh_entry_problems, guideline_problems, overview_problems, verified_problems, vision_problems
from .project import changes_dir, component_entries, design_ids, overview_app_paths, persona_ids, spec_read, wiki_specs
from .changemech import _git, change_next_id, read_text, verified_update, write_text
from .cycle import gate_verdict, record_reasons
from .source import CASES_PATH, RECORD_PATH, CI_POLL, CI_WAIT, _sleep, accept_scope, component_duplicates, design_entry_changed, design_gate, fix_texts, run_name, scenario_case
from .frame import PROTO_BYTES, PROTO_FORBIDDEN, _results_problems, committed_raw, csv, jsonarg, project_command


@check("build.decision")
def review_decision(ctx):
    """--arg reviews=<json: [{persona, verdict, defects: [{class, blocking, text}]}]>: the blocking defects, by class"""
    return [problem("blocking-defect", persona=r.get("persona"), class_=d.get("class"), text=str(d.get("text", ""))[:120])
            for r in jsonarg(ctx, "reviews", []) for d in r.get("defects", []) if d.get("blocking")]


@check("build.pr-ci", gh=True)
def pr_ci_check(ctx):
    """[--arg pr=N: else the PR `pr open --run` noted in the run] [--arg wait=<seconds>, default `CI_WAIT`]: waits while the CI is pending or has no check yet, then the
    verdict of `pilot.py pr ci`: green (ok), `ci-red` (`failed` lists the checks, at once), `ci-timeout` (still not settled when `wait` is spent), `ci-no-pr` (no PR known)."""
    number = ctx.args.get("pr") or ctx.run.get("pr")
    if not number:
        return [problem("ci-no-pr", hint="`pilot.py pr open --run <run>` notes the PR in the run, or pass --arg pr=<n>")]
    wait, waited = int(ctx.args.get("wait", CI_WAIT)), 0
    while True:
        verdict = ctx.machine.pr_ci(int(number))
        if verdict["ci"] == "green":
            return []
        if verdict["ci"] == "red":
            return [problem("ci-red", failed=verdict["failed"])]
        if waited >= wait:
            return [problem("ci-timeout", last="ci-no-check-yet" if verdict.get("ci_reason") else "ci-pending", waiting=verdict["waiting"], waited=waited)]
        _sleep(CI_POLL)
        waited += CI_POLL


CHECKS["proto.pr-ci"] = CHECKS["tech.pr-ci"] = pr_ci_check


@check("accept.eligibility")
def accept_eligibility(ctx):
    """--arg target=<capability | capability#R4> --arg deployed=<json: version, contains [commits], healthy> [--arg persona=P3] --arg executant=human|ai
    The target exists on the wiki and has requirements to verify (`already-verified` otherwise), the deployed version contains the last commit that touched the capability (`not-deployed`),
    the environment is healthy, the persona exists, an AI executant is refused (`human-required`) when a scenario is `BY human`."""
    try:
        cap, ids, scenarios = accept_scope(ctx)
    except BadArg as err:
        return [problem("target-not-found", detail=str(err))]
    problems = []
    if not ids:
        problems.append(problem("already-verified", capability=cap))
    dep = jsonarg(ctx, "deployed")
    if dep is None:
        return problems + [problem("deployed-missing")]
    last = _git(ctx.root, "log", "-1", "--format=%H", "--", f"wiki/{cap}.md").strip()
    if last and last not in set(dep.get("contains", [])):
        problems.append(problem("not-deployed", commit=last))
    if not dep.get("healthy", True):
        problems.append(problem("environment-unhealthy"))
    persona = ctx.args.get("persona")
    if persona and persona != "none" and persona not in persona_ids(ctx.root):
        problems.append(problem("unknown-persona", persona=persona))
    if ctx.args.get("executant") == "ai" and any(case["by"] == "human" for case in (scenario_case(k, v) for k, v in scenarios.items())):
        problems.append(problem("human-required"))
    return problems


@check("accept.cases")
def accept_cases(ctx):
    """--arg target=<capability | capability#R4>: an action. Writes `.pilot/accept/cases.json`, one case per scenario of the requirements to verify, GIVEN / WHEN / THEN copied verbatim; the QA only adds `how`."""
    cap, ids, scenarios = accept_scope(ctx)
    cases = [scenario_case(k, v) for k, v in scenarios.items()]
    write_text(os.path.join(ctx.root, CASES_PATH), json.dumps({"target": ctx.need("target"), "cases": cases}, ensure_ascii=False, indent=1) + "\n")
    return [problem("cases-written", info=True, cases=len(cases), requirements=ids)]


@check("accept.check")
def accept_plan_check(ctx):
    """--arg target=<capability | capability#R4>: the case file (`.pilot/accept/cases.json`) ties each case to a scenario (`case-without-source`), has one per scenario (`scenario-without-case`) and leaves
    GIVEN / WHEN / THEN as written (`case-altered`)."""
    path = os.path.join(ctx.root, CASES_PATH)
    if not os.path.isfile(path):
        return [problem("cases-missing")]
    plan = json.loads(read_text(path))
    problems = validate_json(plan, formats()["formats"]["recipe-plan"]["json"])
    if problems:
        return problems
    _cap, _ids, scenarios = accept_scope(ctx)
    wanted = {k: scenario_case(k, v) for k, v in scenarios.items()}
    got = {c["source"]: c for c in plan["cases"]}
    out = [problem("case-without-source", source=s) for s in sorted(set(got) - set(wanted))] + [problem("scenario-without-case", source=s) for s in sorted(set(wanted) - set(got))]
    out += [problem("case-altered", source=s) for s in sorted(set(got) & set(wanted)) if any(got[s].get(f) != wanted[s][f] for f in ("given", "when", "then", "by"))]
    return out


@check("accept.dossier")
def accept_dossier(ctx):
    """--arg record=<json or path to a JSON file>: every case of `.pilot/accept/cases.json` has a result, with its proof or a comment."""
    rec = jsonarg(ctx, "record")
    problems = validate_json(rec, formats()["formats"]["recipe-record"]["json"])
    if problems:
        return problems
    write_text(os.path.join(ctx.root, RECORD_PATH), json.dumps(rec, ensure_ascii=False) + "\n")  # what the gate's condition reads
    plan = json.loads(read_text(os.path.join(ctx.root, CASES_PATH)))
    done = {r["case"]: r for r in rec["results"]}
    for case in plan["cases"]:
        r = done.get(case["id"])
        if r is None:
            problems.append(problem("case-without-result", case=case["id"]))
        elif not (r.get("proof") or r.get("comment")):
            problems.append(problem("result-without-proof", case=case["id"]))
    return problems


@condition("accept.gate-required")
@check("accept.gate-required")
def accept_gate_required(ctx):
    """--arg target --arg record=<json>: with an AI executor only (a human's verdict is the validation). `always` opens it; `smart` opens on a failed case, an assumption to settle or a rework."""
    if ctx.args.get("executant") == "human":
        return [problem("gate-not-required", gate="accept", reason="a human executor decides")]
    rec = jsonarg(ctx, "record", {}) or {}
    kept = os.path.join(ctx.root, RECORD_PATH)
    if not rec and os.path.isfile(kept):
        rec = json.loads(read_text(kept))
    failed = any(r.get("result") == "ko" for r in rec.get("results", []))
    return gate_verdict(ctx, "accept", lambda: (["failed-case"] if failed else []) + record_reasons(ctx))


@check("accept.record")
def accept_record(ctx):
    """--arg target --arg record=<json> --arg version=<app version> [--arg by=<login>]: an action. The scenarios whose cases passed mark their requirement `verified` (every scenario of a requirement ok) in `wiki/verified.json`;
    the failed ones create a `skip_specs` change `from` the run (one ticket per failed scenario, `allowed_paths` the files the delivering commit touched), checked by the plan checks before it is written."""
    rec = jsonarg(ctx, "record")
    cap, ids, scenarios = accept_scope(ctx)
    plan = json.loads(read_text(os.path.join(ctx.root, CASES_PATH)))
    results = {r["case"]: r for r in rec["results"]}
    failed = [c for c in plan["cases"] if results.get(c["id"], {}).get("result") != "ok"]
    failed_reqs = {c["source"].split("#")[1].split(".")[0] for c in failed}
    ok_keys = [f"{cap}#{r}" for r in ids if r not in failed_reqs]
    out = []
    if ok_keys:
        meta = {"app_version": ctx.args.get("version", ""), "by": ctx.args.get("by", rec.get("validated_by", "")), "executor": rec["executant"], "persona": rec.get("persona"), "run": run_name(ctx)}
        res = verified_update(ctx.root, ok_keys, meta)
        if not res["ok"]:
            return [problem("verified-not-written", **{k: v for k, v in res.items() if k != "ok"})]
        out.append(problem("verified", info=True, requirements=ok_keys))
    if failed:
        last = _git(ctx.root, "log", "-1", "--format=%H", "--", f"wiki/{cap}.md").strip()
        files = [f for f in _git(ctx.root, "show", "--name-only", "--format=", last).split() if not f.startswith(("wiki/", "changes/", "architecture/")) and f != DESIGN_FILE] if last else []
        if not files:
            return out + [problem("no-allowed-paths", capability=cap, hint="no file of the delivering commit is code: the human names the paths")]
        paths = sorted({os.path.dirname(f) + "/**" if os.path.dirname(f) else f for f in files})
        check_cmd = project_command(ctx.root, "test") or "true"
        cid = change_next_id(ctx.root)
        rows = [{"source": c["source"], "paths": paths, "check": check_cmd, "comment": results.get(c["id"], {}).get("comment") or "see the recette record"} for c in failed]
        change_text, plan_text = fix_texts(cid, run_name(ctx), f"Fix {cap}", rows)
        found = change_problems(parse_spec(change_text), cid, {}, wiki_specs(ctx.root)) + plan_problems(parse_spec(plan_text), cid, parse_spec(change_text), wiki_specs(ctx.root), {}, None, None)
        if found:
            return out + [problem("fix-plan-invalid", problems=[p["code"] for p in found])]
        write_text(os.path.join(ctx.root, "changes", cid, "change.md"), change_text)
        write_text(os.path.join(ctx.root, "changes", cid, "plan.md"), plan_text)
        out.append(problem("fix-change-created", info=True, change=cid, tickets=len(rows)))
    return out


@check("proto.design-check")
def design_check(ctx):
    """--arg entry=<path>"""
    doc = ctx.doc("entry")
    problems = validate_markdown("design-entry", doc, ctx)
    problems += [problem("missing-frontmatter", key=k) for k in ("id", "title", "description") if not front_value(doc["front"], k)]
    tokens = {t["id"]: t["fields"] for t in doc["sections"].get("Tokens", [])}
    for tid, f in tokens.items():
        for theme in ("light", "dark"):
            if f.get(theme) is None:
                problems.append(problem("theme-incomplete", token=tid, theme=theme))
        on = f.get("on")
        if on:
            if on not in tokens:
                problems.append(problem("unknown-token", token=tid, on=on))
                continue
            for theme in ("light", "dark"):
                fg, bg = f.get(theme, ""), tokens[on].get(theme, "")
                if HEX_RE.match(fg) and HEX_RE.match(bg) and contrast(fg, bg) < 4.5:
                    problems.append(problem("contrast-below-aa", token=tid, on=on, theme=theme, ratio=round(contrast(fg, bg), 2)))
    seen = {}
    for tid, f in tokens.items():
        key = (f.get("light"), f.get("dark"))
        if key in seen:
            problems.append(problem("duplicate-value", tokens=[seen[key], tid]))
        seen[key] = tid
    required = formats()["formats"]["design-entry"]["required_states"]
    for c in doc["sections"].get("Components", []):
        have = {s.strip() for s in c["fields"].get("states", "").split(",")}
        missing = [s for s in required.get(c["fields"].get("category"), []) if s not in have]
        if missing:
            problems.append(problem("states-missing", component=c["id"], states=missing))
        problems += [problem("unknown-token", component=c["id"], token=t.strip()) for t in c["fields"].get("tokens", "").split(",")
                     if t.strip() and t.strip() not in tokens]
    problems += component_duplicates(doc, ctx.previous("entry"))
    return problems


def _design_only(ctx):
    return (ctx.run or {}).get("mode") == "design"


@condition("proto.mockup-needed")
def proto_mockup_needed(ctx):
    """A prototype run builds a mockup; a design-only run (`data.mode` = `design`) does not."""
    return [problem("design-only")] if _design_only(ctx) else []


@condition("proto.gap")
def proto_gap(ctx):
    """The mockup has elements outside the design system (`data.gap`, noted after `proto.check`): the human is asked, whatever the gate mode."""
    return [] if not _design_only(ctx) and (ctx.run or {}).get("gap") else [problem("no-design-gap")]


@condition("proto.design-needed")
def proto_design_needed(ctx):
    """A design-system entry is written: a design-only run, a gap the human decided to close (`data.gap`), or one already written for this run (`data.written_gap`: the mockup rebuilt since is compared with it)."""
    return [] if _design_only(ctx) or (ctx.run or {}).get("gap") or (ctx.run or {}).get("written_gap") else [problem("no-design-entry")]


@condition("proto.gate-required")
@check("proto.gate-required")
def design_gate_required(ctx):
    """[--arg entry=<path>, else the design system]: the acceptance gate. A prototype always has it, unless already rejected (`data.verdict`). A design-only run follows the mode: under `smart`,
    on a challenge, an assumption, a rework, or a change to an existing token, component or rule (a plain addition passes)."""
    if (ctx.run or {}).get("verdict") == "rejected":
        return [problem("gate-not-required", gate="gate", reason="the prototype is rejected: only the kept elements go on")]
    return design_gate(ctx, "gate", True, design_entry_changed) if _design_only(ctx) else []


@condition("proto.gate-2-required")
@check("proto.gate-2-required")
def design_gate_2_required(ctx):
    """[--arg entry=<path>]: the gate on the implementation, when there is an entry. Under `always` it opens; under `smart` on a challenge, an assumption or a rework."""
    return proto_design_needed(ctx) or design_gate(ctx, "gate-2", True, lambda _ctx: False)


@check("proto.check-2")
def design_results_check(ctx):
    """--arg results=<json: build_ok, theme_identical, a11y_violations [], rules_ok, examples_ok, rule_nonempty> --arg entry=<path> --arg captures=<json list of the capture file names>:
    `capture-missing` for each state of each component of the entry with no capture whose name starts with `<Component>-<state>` (any case, any extension)"""
    res = jsonarg(ctx, "results")
    problems = _results_problems(ctx, (("build_ok", "build-failing"), ("theme_identical", "theme-edited-by-hand"),
                                       ("rules_ok", "rules-failing"), ("examples_ok", "examples-failing"), ("rule_nonempty", "empty-rule")))
    names = [os.path.splitext(os.path.basename(str(c)))[0].lower() for c in ctx.json("captures")]
    for c in ctx.doc("entry")["sections"].get("Components", []):
        for state in (s.strip() for s in c["fields"].get("states", "").split(",") if s.strip()):
            if not any(n.startswith(f"{c['id']}-{state}".lower()) for n in names):
                problems.append(problem("capture-missing", component=c["id"], state=state))
    return problems + [problem("a11y-violation", detail=v) for v in res.get("a11y_violations", [])]


@check("proto.check")
def proto_check(ctx):
    """--arg html=<path> --arg parcours=a,b [--arg render=<json: tap_ok, contrast_ok, keyboard_ok, unreachable []>] [--arg tokens=<design entry path>]"""
    with open(ctx.path("html"), encoding="utf-8") as handle:
        html = handle.read()
    problems = []
    if not html.strip():
        problems.append(problem("empty"))
    if len(html.encode("utf-8")) > PROTO_BYTES:
        problems.append(problem("too-large", bytes=len(html.encode("utf-8"))))
    scan = re.sub(r'xmlns(?::\w+)?\s*=\s*"[^"]*"', "", html)
    problems += [problem("not-self-contained", what=label) for pattern, label in PROTO_FORBIDDEN if pattern.search(scan)]
    if not re.search(r"<meta[^>]+name=[\"']viewport", html, re.I):
        problems.append(problem("no-viewport"))
    covered = set(re.findall(r'data-parcours="([^"]+)"', html))
    covered = {p for group in covered for p in group.split()}
    problems += [problem("parcours-without-screen", parcours=p) for p in csv(ctx, "parcours") if p not in covered]
    problems += [problem("screen-without-parcours", screen=s) for s in screens_without_parcours(html)]
    render = jsonarg(ctx, "render", None)
    if render is None:
        problems.append(problem("not-rendered"))
    else:
        problems += [problem(code) for key, code in (("tap_ok", "tap-targets-below-44px"), ("contrast_ok", "contrast-below-aa"),
                                                      ("keyboard_ok", "not-keyboard-usable")) if not render.get(key)]
        problems += [problem("unreachable", what=u) for u in render.get("unreachable", [])]
    if "tokens" in ctx.args:
        tokens = ctx.doc("tokens")["sections"].get("Tokens", [])
        known = {v.lower() for t in tokens for v in (t["fields"].get("light"), t["fields"].get("dark")) if v}
        used = sorted({c.lower() for c in re.findall(r"#[0-9a-fA-F]{3,6}\b", html)} - known)
        if used:
            problems.append({"code": "outside-design-system", "values": used, "info": True})
    return problems


@check("spec.capability")
def spec_capability(ctx):
    """--arg entries=<csv of wiki capability paths>"""
    out, specs, personas = [], wiki_specs(ctx.root), persona_ids(ctx.root)
    for rel in csv(ctx, "entries"):
        try:
            doc = read_spec(os.path.join(ctx.root, rel))
        except OSError:
            out.append(problem("entry-not-found", entry=rel))
            continue
        out += [dict(p, entry=rel) for p in capability_problems(doc, os.path.basename(rel)[:-3], personas, set(specs) | {os.path.basename(r)[:-3] for r in csv(ctx, "entries")})]
        out += [dict(p, entry=rel) for s in doc["sections"] for b in s["blocks"] if b["type"] == "Requirement" for p in filler_scenario_problems(b)]  # every entry the run writes, whole
        out += [dict(p, entry=rel) for p in growth_problem("capability-too-long", entry_words(doc), 0, spec_formats()["limits"]["wiki_entry_words"])]
    return out


@check("spec.persona")
def spec_persona(ctx):
    """--arg entry=<path of wiki/personas.md>"""
    return persona_problems(spec_read(ctx, "entry"))


@check("spec.change")
def spec_change(ctx):
    """--arg change=<CHG id>: `changes/<ID>/change.md`, its `specs/` and `VISION.md`."""
    cid, folder = changes_dir(ctx)
    doc = read_spec(os.path.join(folder, "change.md"))
    specs = {os.path.basename(p)[:-3]: read_spec(p) for p in sorted(glob.glob(os.path.join(folder, "specs", "*.md")))}
    extra = [n for n in os.listdir(folder) if n != "change.md"]
    return change_problems(doc, cid, specs, wiki_specs(ctx.root) | ({"personas": read_spec(os.path.join(ctx.root, "wiki", "personas.md"))} if os.path.isfile(os.path.join(ctx.root, "wiki", "personas.md")) else {}), extra)


@check("spec.plan")
def spec_plan(ctx):
    """--arg change=<CHG id> [--arg critical=<csv of globs>]: `changes/<ID>/plan.md` against the change, the wiki, the overview and the design system."""
    cid, folder = changes_dir(ctx)
    plan = read_spec(os.path.join(folder, "plan.md"))
    change = read_spec(os.path.join(folder, "change.md")) if os.path.isfile(os.path.join(folder, "change.md")) else None
    deltas = {os.path.basename(p)[:-3]: read_spec(p) for p in sorted(glob.glob(os.path.join(folder, "specs", "*.md"))) if os.path.basename(p) != "personas.md"}
    apps = set(overview_app_paths(ctx.root)) or None
    return plan_problems(plan, cid, change, wiki_specs(ctx.root), deltas, apps, design_ids(ctx.root), component_entries(ctx.root))


@check("spec.guideline")
def spec_guideline(ctx):
    """--arg entries=<csv of guideline, component or runbook paths>"""
    out, apps = [], overview_app_paths(ctx.root)
    for rel in csv(ctx, "entries"):
        try:
            doc = read_spec(os.path.join(ctx.root, rel))
        except OSError:
            out.append(problem("entry-not-found", entry=rel))
            continue
        m = re.match(r"architecture/apps/([^/]+)/guidelines/", rel)
        raw = committed_raw(ctx.root, rel)
        out += [dict(p, entry=rel) for p in guideline_problems(doc, os.path.basename(rel)[:-3], apps.get(m.group(1)) if m else None) + fresh_entry_problems(doc, parse_spec(raw) if raw is not None else None)]
        if m and m.group(1) not in apps:
            out.append(problem("app-not-declared", entry=rel, app=m.group(1)))
    return out


@check("spec.overview")
def spec_overview(ctx):
    """--arg entry=<path of architecture/OVERVIEW.md>"""
    return overview_problems(spec_read(ctx, "entry"), ctx.root)


@check("spec.vision")
def spec_vision(ctx):
    """--arg entry=<path of wiki/VISION.md>"""
    return vision_problems(spec_read(ctx, "entry"))


@check("spec.verified")
def spec_verified(ctx):
    """--arg entry=<path of wiki/verified.json>"""
    try:
        with open(ctx.path("entry"), encoding="utf-8") as handle:
            text = handle.read()
    except OSError as err:
        raise BadArg("entry", str(err)[:200])
    return verified_problems(text, wiki_specs(ctx.root))

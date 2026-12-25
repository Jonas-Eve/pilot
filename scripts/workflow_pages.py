#!/usr/bin/env python3
"""Maintainers' tool, never copied into a project: renders the workflow pages (one per workflow, the `document` pattern, the overview) from the workflow
data, as standalone HTML files ready to publish as private Claude Artifacts. The pages are never written by hand: the data is the source.

Usage: python3 scripts/workflow_pages.py --out DIR      # writes DIR/<id>.html for each workflow, DIR/document.html and DIR/overview.html. Stdlib only."""
import argparse
import html
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pilot  # noqa: E402

e = lambda x: html.escape(str(x), quote=True)
KIND = {"human-start": ("HUMAN", "h"), "human-gate": ("HUMAN · GATE", "g"), "human-optional": ("HUMAN · IF NEEDED", "o"), "agent": ("AI", "a"), "validator": ("VALIDATOR", "v"),
        "check": ("CODE", "c"), "judge": ("JUDGE", "j"), "wait": ("WAIT", "w"), "end": ("END", "s")}
CSS = """:root{--bg:#f4f7f6;--surface:#fff;--ink:#14201f;--muted:#566664;--line:#d6dfdd;--edge:#6f8280;--back:#b5501a;--h:#0e6b66;--h-bg:#dcf0ee;--a:#474c8c;--a-bg:#e7e8f6;--v:#6b3d8f;--v-bg:#efe4f7;--c:#555;--c-bg:#ececec;--j:#8a5d00;--j-bg:#f6eed0;--w:#a33;--w-bg:#fbe4e4;--s:#14201f;--s-bg:#d6dfdd;--font:"Inter",system-ui,sans-serif;--mono:"JetBrains Mono",ui-monospace,monospace}
@media(prefers-color-scheme:dark){:root{--bg:#0f1716;--surface:#172221;--ink:#e6eeed;--muted:#9bb0ad;--line:#2b3b39;--edge:#86a09c;--back:#f0955f;--h:#5fd0c8;--h-bg:#12302e;--a:#a9adf0;--a-bg:#23264a;--v:#d3a8f0;--v-bg:#35204a;--c:#bbb;--c-bg:#2a2a2a;--j:#e8c75a;--j-bg:#352c0c;--w:#f59a9a;--w-bg:#401c1c;--s:#e6eeed;--s-bg:#2b3b39}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 var(--font);padding:32px max(16px,env(safe-area-inset-left,0px)) 64px}
main{max-width:980px;margin:0 auto;display:flex;flex-direction:column;gap:28px}h1{font-size:clamp(1.7rem,4vw,2.4rem);line-height:1.15;margin:0}h2{font-size:1rem;margin:0}h3,h4,p,ul,ol{margin:0}
.eyebrow,.sub,.note{color:var(--muted);font-size:.85rem}.eyebrow{font-family:var(--mono);letter-spacing:.04em}code{font-family:var(--mono);font-size:.82em;background:var(--surface);border:1px solid var(--line);border-radius:4px;padding:0 4px}
.chips{display:flex;flex-wrap:wrap;gap:6px}.chip{border:1px solid var(--line);background:var(--surface);border-radius:999px;padding:1px 10px;font-size:.8rem}
.contract{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px}.contract div,.notes div,.box{background:var(--surface);border:1px solid var(--line);border-radius:10px;padding:12px 14px}.contract h4,.notes h4{font-size:.78rem;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin-bottom:4px}
.diagram{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:12px;overflow-x:auto}.diagram svg{display:block;width:100%;min-width:640px;height:auto}
.b rect{stroke-width:1.5}.b text{font-family:var(--font);fill:var(--ink);text-anchor:middle}.b .k{font-size:9px;letter-spacing:.08em;fill:var(--muted)}.b .t{font-size:13px;font-weight:600}.e{fill:none;stroke:var(--edge);stroke-width:1.5}.bk{fill:none;stroke:var(--back);stroke-width:1.5;stroke-dasharray:5 4}.lb{font-size:10px;fill:var(--back);font-family:var(--font);paint-order:stroke;stroke:var(--surface);stroke-width:4px}
.kh rect{fill:var(--h-bg);stroke:var(--h)}.kg rect{fill:var(--h-bg);stroke:var(--h);stroke-width:3.5}.ko rect{fill:var(--surface);stroke:var(--h);stroke-dasharray:6 4}.ka rect{fill:var(--a-bg);stroke:var(--a)}.kv rect{fill:var(--v-bg);stroke:var(--v)}.kc rect{fill:var(--c-bg);stroke:var(--c)}.kj rect{fill:var(--j-bg);stroke:var(--j)}.kw rect{fill:var(--w-bg);stroke:var(--w)}.ks rect{fill:var(--s-bg);stroke:var(--s)}
.steps{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:14px}.step{display:grid;grid-template-columns:36px minmax(0,1fr);gap:12px}.num{width:36px;height:36px;border-radius:50%;display:grid;place-items:center;font:600 .8rem var(--mono);background:var(--surface);border:2px solid var(--edge)}
.card{background:var(--surface);border:1px solid var(--line);border-left-width:5px;border-radius:10px;padding:12px 14px;display:grid;gap:10px}.kh .card,.kg .card,.ko .card{border-left-color:var(--h)}.ka .card{border-left-color:var(--a)}.kv .card{border-left-color:var(--v)}.kc .card{border-left-color:var(--c)}.kj .card{border-left-color:var(--j)}.kw .card{border-left-color:var(--w)}.ks .card{border-left-color:var(--s)}
.card header{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:baseline}.card .kind{font:600 .7rem var(--mono);letter-spacing:.08em;color:var(--muted)}.card h3{font-size:1.05rem}.actor{color:var(--muted);font-size:.85rem}
.io{display:grid;grid-template-columns:1fr 1fr;gap:12px}.io h4{font-size:.72rem;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);margin-bottom:4px}.io ul{list-style:none;padding:0;display:grid;gap:5px}.io li{display:flex;gap:8px;align-items:baseline;font-size:.88rem}.ty{flex:none;font:600 .62rem var(--mono);letter-spacing:.04em;border:1px solid var(--line);border-radius:4px;padding:0 5px;color:var(--muted)}
.fail{font-size:.85rem;color:var(--back);margin:0}.q{font-size:.85rem;color:var(--muted);padding-left:1.2em}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:.8rem;color:var(--muted)}@media(max-width:720px){.io{grid-template-columns:1fr}}"""


def page(title, body, desc=""):
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>{e(title)}</title>'
            f'<style>{CSS}</style></head><body><main>{body}</main></body></html>')


def code_md(s):
    parts = str(s).split("`")
    return "".join(f"<code>{e(p)}</code>" if i % 2 else e(p) for i, p in enumerate(parts))


def io_list(items):
    return "<ul>" + "".join(f'<li><span class="ty">{e(t)}</span><span>{code_md(x)}</span></li>' for t, x in items) + "</ul>"


def edges_of(steps):
    """The side edges of the diagram: [(from index, to index, label)] for each way back (or ahead) that is not the next step."""
    idx = {s["id"]: i for i, s in enumerate(steps)}
    out = []
    for i, s in enumerate(steps):
        f = s.get("on_fail")
        if f and f["to"] in idx:
            out.append((i, idx[f["to"]], f"fail ×{f['max']}"))
        if s.get("loop_to") in idx:
            out.append((i, idx[s["loop_to"]], "answer" if s["kind"] == "human-optional" else "loop"))
        for r in s.get("on_reject") or []:
            if r["to"] in idx:
                out.append((i, idx[r["to"]], r["label"]))
    return out


def diagram(steps):
    bw, bh, gap, x0, top = 360, 54, 34, 220, 14
    ys = [top + i * (bh + gap) for i in range(len(steps))]
    height = ys[-1] + bh + 20
    out = [f'<svg viewBox="0 0 800 {height}" role="img" aria-label="Flow of the workflow"><defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="var(--edge)"/></marker>'
           '<marker id="ab" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="var(--back)"/></marker></defs>']
    for i in range(len(steps) - 1):
        if steps[i + 1].get("jump_only"):
            continue
        out.append(f'<path class="e" d="M{x0 + bw // 2},{ys[i] + bh} V{ys[i + 1]}" marker-end="url(#ah)"/>')
    left = right = 0
    for k, (a, b, label) in enumerate(edges_of(steps)):
        if k % 2:
            left += 1; x = x0 - 14 - 16 * left; xa = x0; xb = x0; tx = x + 3; anchor = "start"
        else:
            right += 1; x = x0 + bw + 14 + 16 * right; xa = x0 + bw; xb = x0 + bw; tx = x - 3; anchor = "end"
        ya, yb = ys[a] + bh // 2, ys[b] + bh // 2
        out.append(f'<path class="bk" d="M{xa},{ya} H{x} V{yb} H{xb}" marker-end="url(#ab)"/><text class="lb" x="{tx}" y="{ya - 3}" text-anchor="{anchor}">{e(label)}</text>')
    for i, s in enumerate(steps):
        label, cls = KIND.get(s["kind"], (s["kind"].upper(), "c"))
        rx = 27 if s["kind"] == "end" else 9
        out.append(f'<a href="#s{i + 1}"><g class="b k{cls}"><rect x="{x0}" y="{ys[i]}" width="{bw}" height="{bh}" rx="{rx}"/><text class="k" x="{x0 + bw // 2}" y="{ys[i] + 17}">{e(label)}</text>'
                   f'<text class="t" x="{x0 + bw // 2}" y="{ys[i] + 38}">{i + 1} · {e(s["title"])}</text></g></a>')
    return "".join(out) + "</svg>"


def card(i, s):
    label, cls = KIND.get(s["kind"], (s["kind"].upper(), "c"))
    meta = []
    if s.get("agents"):
        meta.append("Agent: " + ", ".join(f'<span class="chip">{e(a["persona"])}</span>' for a in s["agents"]))
    for key, name in (("task", "Task doc"), ("check", "Check"), ("judge", "Judge"), ("open_if", "Opens if"), ("only_if", "Only if")):
        if s.get(key):
            meta.append(f'{name}: <code>{e(s[key])}</code>')
    notes = []
    f = s.get("on_fail")
    if f:
        notes.append(f'<p class="fail">↻ On failure back to <b>{e(f["to"])}</b>, at most {f["max"]} times, then <b>{e(f["then"])}</b>.</p>')
    if s.get("loop_to"):
        notes.append(f'<p class="fail">↻ Back to <b>{e(s["loop_to"])}</b>.</p>')
    for r in s.get("on_reject") or []:
        notes.append(f'<p class="fail">↻ Rejected ({e(r["label"])}): back to <b>{e(r["to"])}</b>.</p>')
    if s.get("questions"):
        notes.append('<ol class="q">' + "".join(f'<li>{code_md(q["q"])} <span class="note">fails on {e(q["fail_on"])}</span></li>' for q in s["questions"]) + "</ol>")
    body = (f'<div class="io"><div><h4>Input</h4>{io_list(s.get("in") or [])}</div><div><h4>Output</h4>{io_list(s.get("out") or [])}</div></div>') if (s.get("in") or s.get("out")) else ""
    return (f'<li class="step k{cls}" id="s{i + 1}"><span class="num">{i + 1}</span><div class="card"><header><span class="kind">{e(label)}</span><h3>{e(s["title"])}</h3>'
            f'<span class="actor">{code_md(s.get("actor", ""))}</span></header>{("<p class=sub>" + " · ".join(meta) + "</p>") if meta else ""}{body}{"".join(notes)}</div></li>')


LEGEND = '<div class="legend">' + "".join(f"<span>{e(v[0].title())}</span>" for v in KIND.values()) + "</div>"


def render_workflow(data, raw):
    doc = data.get("doc") or {}
    c = {"consumes": [], "claims": None, "produces": [], **(data.get("contract") or {})}
    chips = [f'<span class="chip">{e(data.get("category", ""))}</span>']
    chips.append("<span class='chip'>takes: " + (e(", ".join(c["consumes"])) or "—") + "</span>")
    if c.get("claims"):
        chips.append(f"<span class='chip'>claims into: {e(c['claims'])}</span>")
    chips.append("<span class='chip'>produces: " + (e(", ".join(c["produces"])) or "—") + "</span>")
    if raw.get("pattern"):
        chips.append(f"<span class='chip'>built on the “{e(raw['pattern'])}” pattern</span>")
    parts = [f'<section><p class="eyebrow">{e(doc.get("eyebrow", data["id"]))}</p><h1>{e(data["title"])}</h1><p class="sub">{code_md(doc.get("lede", ""))}</p><p class="chips" style="margin-top:8px">{"".join(chips)}</p></section>']
    if doc.get("contract"):
        parts.append('<section class="contract">' + "".join(f"<div><h4>{e(h)}</h4><p>{code_md(t)}</p></div>" for h, t in doc["contract"]) + "</section>")
    parts.append(f'<section><h2>The flow at a glance</h2><p class="sub">Numbers link to the cards below. Dashed arrows go back.</p><div class="diagram">{diagram(data["steps"])}</div>{LEGEND}</section>')
    if doc.get("notes"):
        parts.append('<section class="notes"><h2>How it works</h2><div style="display:grid;gap:10px;margin-top:8px">' + "".join(f"<div><h4>{e(h)}</h4><p>{code_md(t)}</p></div>" for h, t in doc["notes"]) + "</div></section>")
    parts.append('<ol class="steps">' + "".join(card(i, s) for i, s in enumerate(data["steps"])) + "</ol>")
    return page(data["title"], "".join(parts))


def render_pattern(pat):
    rows = "".join(f'<tr><td><code>{e(k)}</code></td><td>{code_md(json.dumps(v["default"], ensure_ascii=False)) if "default" in v else "<span class=note>required</span>"}</td></tr>' for k, v in pat["params"].items())
    steps = "".join(f'<li class="step kc"><span class="num">{i + 1}</span><div class="card"><header><span class="kind">{e(s.get("kind", ""))}</span><h3>{e(s.get("title", s.get("id", "")))}</h3></header><p class="sub">id <code>{e(s.get("id", ""))}</code>'
                    + (f' · task <code>{e(s["task"])}</code>' if s.get("task") else "") + "</p></div></li>" for i, s in enumerate(pat["steps"]))
    body = (f'<section><p class="eyebrow">Pattern</p><h1>The “document” pattern</h1><p class="sub">The skeleton shared by the workflows that write a document: intent, audit, challenge, writing, code checks, judge, validation, gate. '
            f'A workflow declares <code>pattern: "document"</code>, its <code>params</code> and its own steps; <code>pilot.py workflow show</code> serves the expanded form.</p></section>'
            f'<section><h2>Steps of the pattern</h2><ol class="steps" style="margin-top:8px">{steps}</ol></section><section class="box"><h2>Parameters</h2><table style="width:100%;margin-top:8px;font-size:.85rem"><tbody>{rows}</tbody></table></section>')
    return page("The document pattern", body)


def render_overview(datas):
    rows = ""
    for d in (x for x in datas if not x.get("internal")):  # an internal workflow has no command
        c = {"consumes": [], "claims": None, "produces": [], **(d.get("contract") or {})}
        rows += (f'<tr><td><code>/pilot-{e(d["id"])}</code></td><td>{e(d["title"])}</td><td>{e(d.get("category", ""))}</td><td>{e(", ".join(c["consumes"]) or "—")}</td>'
                 f'<td>{e(c.get("claims") or "—")}</td><td>{e(", ".join(c["produces"]) or "—")}</td><td>{len(d["steps"])}</td></tr>')
    chain = "need → tech → build → accept"
    body = (f'<section><p class="eyebrow">Overview</p><h1>The workflows</h1><p class="sub">A request becomes a change (<b>need</b>), then its technical design (<b>tech</b>), then tickets and code (<b>build</b>), then a recette on the deployed main (<b>accept</b>). '
            f'The admin workflow (<b>proto</b>) keeps the prototypes and the design system.</p><p class="chips" style="margin-top:8px"><span class="chip">{chain}</span></p></section>'
            f'<section class="box" style="overflow-x:auto"><table style="width:100%;font-size:.85rem;border-collapse:collapse"><thead><tr><th align=left>Command</th><th align=left>Title</th><th align=left>Kind</th><th align=left>Takes</th><th align=left>Claims into</th><th align=left>Produces</th><th align=left>Steps</th></tr></thead><tbody>{rows}</tbody></table></section>'
            f'<section class="box"><h2>Statuses</h2><ul class="sub" style="margin-top:6px;padding-left:1.2em"><li><code>CHG</code>: to_design → ready → in_build → built; failed</li><li>capability requirements: planned → implemented → verified (<code>wiki/verified.json</code>)</li>'
            f'<li><code>TCK</code>: ready → in_progress → in_review → merged; blocked, failed</li></ul></section>')
    return page("The workflows", body)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    wfs = pilot.load_workflows()
    raw_all = {}
    for wid in sorted(wfs):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "workflows", wid + ".json"), encoding="utf-8") as fh:
            raw_all[wid] = json.load(fh)
    import subprocess
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pilot.py")
    datas = [json.loads(subprocess.check_output([sys.executable, script, "workflow", "show", wid], cwd=args.out)) for wid in sorted(wfs)]
    for d in datas:
        d["id"] = d["workflow"]
        d["internal"] = raw_all[d["id"]].get("internal")
        with open(os.path.join(args.out, d["id"] + ".html"), "w", encoding="utf-8") as fh:
            fh.write(render_workflow(d, raw_all[d["id"]]))
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets", "workflows", "_patterns.json"), encoding="utf-8") as fh:
        pat = json.load(fh)["document"]
    with open(os.path.join(args.out, "document.html"), "w", encoding="utf-8") as fh:
        fh.write(render_pattern(pat))
    with open(os.path.join(args.out, "overview.html"), "w", encoding="utf-8") as fh:
        fh.write(render_overview(datas))
    print(json.dumps({"ok": True, "files": sorted(os.listdir(args.out))}))


if __name__ == "__main__":
    main()

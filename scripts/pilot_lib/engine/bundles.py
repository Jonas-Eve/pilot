"""The wiki and the architecture as read-only bundles: index, show, search, lint, debt."""
import glob
import json
import os
import re
from pilot_lib import checks as pilot_checks
from .constants import ARCH_DIR, WIKI_DIR
from .shell import Refused
from .config import now_iso


class Bundle:
    """A bundle of markdown files in the v14 grammar (`wiki/` or `architecture/`): one entry per file, its id the frontmatter `id`. Read-only: a change of an entry
    goes through a workflow. Subclasses list their files (`_files`) and say what a type's lint is (`_problems`)."""

    ABSENT = "bundle-absent"
    SECTION_BLOCKS, SECTION_TEXT = 40, 400  # what a snapshot gets of an entry: at most so many blocks per section, so many characters per field

    def __init__(self, root):
        self.root = root

    def _files(self):
        """[(type, path)] of the entries, sorted."""
        return []

    def parse(self):
        """Every entry: {id, type, kind, path (under the root), abs, title, description, text, doc}."""
        if not self._present():
            raise Refused({"ok": False, "reason": self.ABSENT, "dir": self.root, "hint": "run /pilot-init"})
        entries = []
        for typ, path in self._files():
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            doc = pilot_checks.parse_spec(text)
            front = doc["front"]
            rel = self._rel(path)
            entries.append({"id": front.get("id") or os.path.basename(path)[:-3], "type": typ, "kind": front.get("kind") or "", "path": rel, "abs": path,
                            "title": front.get("title") or "", "description": front.get("description") or "", "text": text, "doc": doc})
        return entries

    def _rel(self, path):
        return os.path.relpath(path, self.root).replace(os.sep, "/")

    def _present(self):
        return os.path.isdir(self.root)

    def _find(self, ident):
        found = [e for e in self.parse() if e["id"] == ident]
        if not found:
            raise Refused({"ok": False, "reason": "entry-not-found", "id": ident})
        if len(found) > 1:
            raise Refused({"ok": False, "reason": "duplicate-id", "id": ident, "paths": sorted(e["path"] for e in found)})
        return found[0]

    @staticmethod
    def _view(e):
        return {k: e[k] for k in ("id", "type", "title", "description", "path")} | ({"kind": e["kind"]} if e["kind"] else {})

    def index(self, type=None):
        """Every entry in one line: id, type, title, description, path."""
        rows = [self._view(e) for e in self.parse() if not type or e["type"] == type.upper()]
        return {"ok": True, "total": len(rows), "entries": rows}

    def show(self, ident, gh=None):
        e = self._find(ident)
        return {"ok": True, **self._view(e), "text": e["text"], **self._derived(e)}

    def _derived(self, e):
        return {}

    def search(self, query, limit=8):
        terms = [t for t in re.findall(r"\w+", query.lower()) if len(t) > 2]
        scored = []
        for e in self.parse():
            low = e["text"].lower()
            score = sum(low.count(t) + 3 * e["title"].lower().count(t) + 2 * e["description"].lower().count(t) for t in terms)
            if score:
                scored.append((score, e))
        scored.sort(key=lambda x: (-x[0], x[1]["id"]))
        return {"ok": True, "query": query, "results": [self._view(e) | {"score": sc} for sc, e in scored[:limit]]}

    def _problems(self, e, entries):
        return []

    def lint(self, gh=None):
        """The mechanical checks, no judgment: each entry against its format (the same functions as the workflows' checks), ids unique."""
        entries, problems, ids = self.parse(), [], {}
        for e in entries:
            problems += [dict(p, entry=e["path"]) for p in self._problems(e, entries)]
            if e["id"] in ids:
                problems.append({"code": "duplicate-entry-id", "entry": e["path"], "id": e["id"], "other": ids[e["id"]]})
            ids[e["id"]] = e["path"]
        return {"ok": not problems, "total": len(entries), "problems": pilot_checks.with_hints(problems)}

    def _debt(self, e):
        return []

    def debt(self):
        """What the entries hold that a run could no longer write (the rules on new content, applied to the whole entry): per code, and per entry with the worst first. Never a failure: it measures.
        Measured: a wiki capability, an architecture guideline, component or runbook; never the vision, the personas, the overview or the design system. A maintainer's tool, so no skill or link doc lists it."""
        rows, codes = [], {}
        for e in self.parse():
            found = self._debt(e)
            if found:
                by = {}
                for p in found:
                    by[p["code"]] = by.get(p["code"], 0) + 1
                    codes[p["code"]] = codes.get(p["code"], 0) + 1
                rows.append({"entry": e["path"], "count": len(found), "codes": by})
        rows.sort(key=lambda r: (-r["count"], r["entry"]))
        return {"ok": True, "total": len(rows), "entries": rows, "codes": dict(sorted(codes.items(), key=lambda kv: -kv[1]))}

    @classmethod
    def _sections(cls, e):
        """The entry's blocks as `{section: [{type, id, name, fields: {key: text}, children: [ids]}]}`, cut short: a snapshot carries them, never the whole file. A section with prose and no block is one row `{prose}`."""
        cut = lambda v: str(v)[:cls.SECTION_TEXT]
        out = {}
        for s in e["doc"]["sections"]:
            rows = [{"type": b["type"], "id": b["id"], "name": cut(b["name"]), "fields": {x["key"]: cut(x["value"]) for x in b["bullets"] if x["value"]},
                     "children": [c["id"] for c in b["children"]]} | ({"prose": cut(b["prose"].strip())} if b["prose"].strip() else {}) for b in s["blocks"][:cls.SECTION_BLOCKS]]
            if rows or s["prose"].strip():
                out[s["name"]] = rows or [{"prose": cut(s["prose"].strip())}]
        return out

    def snapshot(self, gh=None):
        rows = [self._view(e) | self._row_extra(e) | {"sections": self._sections(e)} for e in self.parse()]
        return {"kind": self.__class__.__name__.lower(), "repo": getattr(gh, "repo", None), "at": now_iso(), "total": len(rows), "truncated": False,
                "entries": rows} | self._snapshot_extra()

    def _row_extra(self, e):
        return {}

    def _snapshot_extra(self):
        return {}


class Wiki(Bundle):
    """The wiki: `VISION.md`, `personas.md` and one file per capability (or flow); the verified record is read, never listed."""
    ABSENT = "wiki-absent"

    def __init__(self, root=None):
        super().__init__(root or WIKI_DIR)

    def _files(self):
        out = []
        for path in sorted(glob.glob(os.path.join(self.root, "*.md"))):
            name = os.path.basename(path)
            if name == pilot_checks.INDEX_NAME:
                continue
            out.append(({"VISION.md": "VISION", "personas.md": "PERSONAS"}.get(name, "CAPABILITY"), path))
        return out

    def _verified(self):
        try:
            with open(os.path.join(self.root, "verified.json"), encoding="utf-8") as handle:
                return json.load(handle).get("verified") or {}
        except (OSError, ValueError, AttributeError):
            return {}

    def _derived(self, e):
        if e["type"] == "CAPABILITY":
            blocks = pilot_checks.wiki_requirements(e["doc"])
            verified = self._verified()
            return {"requirements": [{"id": rid, "name": b["name"], "scenarios": [c["id"] for c in b["children"] if c["type"] == "Scenario"],
                                      "verified": f"{e['id']}#{rid}" in verified} for rid, b in blocks.items()]}
        if e["type"] == "PERSONAS":
            return {"personas": [{"id": pid, "name": b["name"]} for pid, b in pilot_checks.wiki_requirements(e["doc"], "Persona").items()]}
        return {}

    def _row_extra(self, e):
        return {"verified": sorted(k.split("#", 1)[1] for k in self._verified() if k.split("#", 1)[0] == e["id"])} if e["type"] == "CAPABILITY" else {}

    def _debt(self, e):
        return pilot_checks.capability_debt(e["doc"]) if e["type"] == "CAPABILITY" else []

    def _problems(self, e, entries):
        stem = os.path.basename(e["path"])[:-3]
        if e["type"] == "VISION":
            return pilot_checks.vision_problems(e["doc"])
        if e["type"] == "PERSONAS":
            return pilot_checks.persona_problems(e["doc"])
        personas = {pid for x in entries if x["type"] == "PERSONAS" for pid in pilot_checks.wiki_requirements(x["doc"], "Persona")}
        return pilot_checks.capability_problems(e["doc"], stem, personas, {os.path.basename(x["path"])[:-3] for x in entries if x["type"] == "CAPABILITY"})


class Architecture(Bundle):
    """The architecture: `OVERVIEW.md` and the guidelines, components and runbooks (`guidelines/`, and `apps/<app>/guidelines/` for one app), plus the design system
    (`design/design-system.md`, beside this folder), read with them: its `path` is from the repository's root."""
    ABSENT = "architecture-absent"

    def __init__(self, root=None):
        super().__init__(root or ARCH_DIR)

    def _design(self):
        return os.path.join(os.path.dirname(os.path.normpath(self.root)), pilot_checks.DESIGN_FILE)

    def _present(self):
        return os.path.isdir(self.root) or os.path.isfile(self._design())

    def _rel(self, path):
        return pilot_checks.DESIGN_FILE if path == self._design() else super()._rel(path)

    def _files(self):
        out = [("OVERVIEW", os.path.join(self.root, "OVERVIEW.md")), ("DESIGN", self._design())]
        out = [(t, p) for t, p in out if os.path.isfile(p)]
        paths = sorted(glob.glob(os.path.join(self.root, "guidelines", "*.md")) + glob.glob(os.path.join(self.root, "apps", "*", "guidelines", "*.md")))
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                kind = pilot_checks.front_dict(pilot_checks.split_front(handle.read())[0]).get("kind")
            out.append(("RUNBOOK" if kind == "runbook" else "GUIDELINE", path))
        return out

    def _apps(self):
        path = os.path.join(self.root, "OVERVIEW.md")
        if not os.path.isfile(path):
            return {}
        return {b["id"]: pilot_checks.bullet_value(b, "path") or "" for b in pilot_checks.spec_blocks(pilot_checks.read_spec(path), "Apps", "App")}

    def _row_extra(self, e):
        m = re.match(r"apps/([^/]+)/guidelines/", e["path"])
        return {"apps": [m.group(1)]} if m else {}

    def _snapshot_extra(self):
        return {"apps": self._apps()}

    def _derived(self, e):
        if e["type"] == "GUIDELINE":
            return {"rules": [{"id": b["id"], "by": pilot_checks.bullet_value(b, "by")} for b in pilot_checks.spec_blocks(e["doc"], "Rules", "Rule")]}
        return {}

    def _debt(self, e):
        return pilot_checks.fresh_entry_problems(e["doc"]) if e["type"] in ("GUIDELINE", "RUNBOOK") else []

    def _problems(self, e, entries):
        root = os.path.dirname(os.path.abspath(self.root))
        if e["type"] == "OVERVIEW":
            return pilot_checks.overview_problems(e["doc"], root)
        if e["type"] == "DESIGN":
            return pilot_checks.validate_markdown("design-entry", pilot_checks.parse_document(e["text"]), pilot_checks.Ctx())
        m = re.match(r"apps/([^/]+)/guidelines/", e["path"])
        apps = self._apps()
        out = pilot_checks.guideline_problems(e["doc"], os.path.basename(e["path"])[:-3], apps.get(m.group(1)) if m else None)
        return out + ([{"code": "app-not-declared", "app": m.group(1)}] if m and m.group(1) not in apps else [])

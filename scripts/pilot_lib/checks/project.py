"""Reading the project."""
import glob
import os
import subprocess
from .validators import read_doc, split_front
from .context import BadArg
from .core import DESIGN_FILE
from .grammar import as_list, bullet_value, front_dict, parse_spec, read_spec, spec_blocks
from .delta import wiki_requirements
from .lexical import fill_name
from .plan import CHG_ID, plan_tickets


# -- reading the project -------------------------------------------------------------------------------------
NON_CAPABILITY = ("VISION.md", "personas.md", "index.md")


def wiki_specs(root):
    """{capability: parsed file} of `wiki/*.md` (the vision, the personas and the index left out)."""
    out = {}
    for path in sorted(glob.glob(os.path.join(root, "wiki", "*.md"))):
        if os.path.basename(path) not in NON_CAPABILITY:
            out[os.path.basename(path)[:-3]] = read_spec(path)
    return out


def persona_ids(root):
    path = os.path.join(root, "wiki", "personas.md")
    return set(wiki_requirements(read_spec(path), "Persona")) if os.path.isfile(path) else set()


def overview_app_paths(root):
    """{app id: path} of the overview's `### App:` blocks."""
    path = os.path.join(root, "architecture", "OVERVIEW.md")
    if not os.path.isfile(path):
        return {}
    return {b["id"]: bullet_value(b, "path") or "" for b in spec_blocks(read_spec(path), "Apps", "App")}


def design_ids(root):
    """The token and component ids of `design/design-system.md`, or None when there is none."""
    path = os.path.join(root, DESIGN_FILE)
    if not os.path.isfile(path):
        return None
    doc = read_doc(path)
    return {x["id"] for sec in ("Tokens", "Components") for x in doc["sections"].get(sec, [])}


def template_files(root, component):
    """The paths, relative to the project, that the `*.tmpl` files of `templates/<component>/` create (the suffix removed, `{{name}}` not yet replaced)."""
    base = os.path.join(root, "templates", component)
    return sorted(os.path.relpath(os.path.join(d, f), base).replace(os.sep, "/")[:-len(".tmpl")] for d, _dirs, files in os.walk(base) for f in files if f.endswith(".tmpl"))


def rendered_templates(root, components):
    """{path: text} of the template files of `components` ([component id, name] pairs), `{{name}}` replaced."""
    out = {}
    for words in components:
        if len(words) == 2:
            for source in template_files(root, words[0]):
                try:
                    with open(os.path.join(root, "templates", words[0], source + ".tmpl"), encoding="utf-8") as handle:
                        out[fill_name(source, words[1])] = fill_name(handle.read(), words[1])
                except UnicodeDecodeError:
                    continue
    return out


def component_entries(root):
    """{id: {"applies_to": globs, "files": paths of templates/<id>/}} of the `kind: component` entries of the architecture."""
    out = {}
    for pattern in ("guidelines", os.path.join("apps", "*", "guidelines")):
        for path in glob.glob(os.path.join(root, "architecture", pattern, "*.md")):
            with open(path, encoding="utf-8") as handle:
                front = front_dict(split_front(handle.read())[0])
            if front.get("kind") == "component":
                cid = os.path.basename(path)[:-3]
                out[cid] = {"applies_to": as_list(front.get("applies_to")), "files": template_files(root, cid)}
    return out


def change_folder_on_main(root, cid):
    """The change is open: `changes/<ID>/` is on origin/main (the working tree's `changes/` where there is no origin/main)."""
    if subprocess.run(["git", "rev-parse", "--verify", "-q", "refs/remotes/origin/main"], cwd=root, capture_output=True).returncode == 0:
        return subprocess.run(["git", "rev-parse", "--verify", "-q", f"origin/main:changes/{cid}"], cwd=root, capture_output=True).returncode == 0
    return os.path.isdir(os.path.join(root, "changes", cid))


def open_change_paths(root, exclude=""):
    """{branch: [allowed_paths globs]} of the `change/*` branches open on origin (their plan.md), `exclude` being the change itself. A change is open while
    `changes/<ID>/` is on origin/main: a branch whose folder is gone from it (merged) is a leftover, not an open change."""
    out = subprocess.run(["git", "for-each-ref", "--format=%(refname:short)", "refs/remotes/origin/change"], cwd=root, capture_output=True, text=True)
    paths = {}
    for ref in out.stdout.split():
        cid = ref.rsplit("/", 1)[-1]
        if cid == exclude or not CHG_ID.fullmatch(cid):
            continue
        if not change_folder_on_main(root, cid):
            continue
        shown = subprocess.run(["git", "show", f"{ref}:changes/{cid}/plan.md"], cwd=root, capture_output=True, text=True)
        if shown.returncode == 0:
            paths[ref] = sorted({g for t in plan_tickets(parse_spec(shown.stdout)) if t["done"] != "legacy" for g in t["paths"]})
    return paths


def spec_read(ctx, key):
    try:
        return read_spec(ctx.path(key))
    except (OSError, ValueError) as err:
        raise BadArg(key, str(err)[:200])


def changes_dir(ctx):
    cid = ctx.need("change")
    return cid, os.path.join(ctx.root, "changes", cid)

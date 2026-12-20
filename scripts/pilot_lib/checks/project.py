"""Reading the project."""
import glob
import os
import subprocess
from .validators import read_doc
from .context import BadArg
from .grammar import bullet_value, parse_spec, read_spec, spec_blocks
from .delta import wiki_requirements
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
    """The token and component ids of `architecture/design-system.md`, or None when there is none."""
    path = os.path.join(root, "architecture", "design-system.md")
    if not os.path.isfile(path):
        return None
    doc = read_doc(path)
    return {x["id"] for sec in ("Tokens", "Components") for x in doc["sections"].get(sec, [])}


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

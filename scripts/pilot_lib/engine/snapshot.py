"""The wiki and architecture snapshots (cut into database documents or files) and their incremental synchronisation."""
import hashlib
import json
import os
import re
from .shell import Refused
from .config import now_iso
from .bundles import Architecture, Wiki



SNAPSHOT_MAX_BYTES = 240_000  # a database document holds at most 256 KiB


def snapshot_parts(doc):
    """A wiki or architecture snapshot cut into documents of at most SNAPSHOT_MAX_BYTES: same fields, a slice of `entries`, `part` and `parts`."""
    size = lambda value: len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())
    base = size({**doc, "entries": [], "part": 1000, "parts": 1000})
    slices, current, used = [], [], base
    for row in doc["entries"]:
        cost = size(row) + 1
        if current and used + cost > SNAPSHOT_MAX_BYTES:
            slices.append(current)
            current, used = [], base
        current.append(row)
        used += cost
    slices.append(current)
    return [{**doc, "entries": rows, "part": n, "parts": len(slices)} for n, rows in enumerate(slices, 1)]


def write_snapshot_files(doc, directory):
    """Write the parts of `doc` as `<directory>/data/<kind>-<n>.json`, the files a cockpit page loads from beside itself. `files` lists them as `publish_files` takes them."""
    os.makedirs(os.path.join(directory, "data"), exist_ok=True)
    files = []
    for part in snapshot_parts(doc):
        name = f"data/{doc['kind']}-{part['part']}.json"
        with open(os.path.join(directory, name), "w", encoding="utf-8") as handle:
            json.dump(part, handle, ensure_ascii=False, separators=(",", ":"))
        files.append({"as": name, "path": os.path.join(directory, name)})
    return {"ok": True, "files": files, "parts": len(files), "total": doc["total"], "truncated": doc["truncated"]}


def write_snapshot(doc, out):
    """Write the parts of `doc`: part 1 to `out`, part n to `out` with `.n` before its extension. The files are listed in the answer."""
    root, ext = os.path.splitext(out)
    files, documents = [], []
    for part in snapshot_parts(doc):
        path = out if part["part"] == 1 else f"{root}.{part['part']}{ext}"
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(part, handle, ensure_ascii=False, separators=(",", ":"))
        files.append(path)
        documents.append({"file": path, "id_suffix": "" if part["part"] == 1 else f"--{part['part']}"})
    return {"ok": True, "file": out, "files": files, "documents": documents, "parts": len(files), "total": doc["total"], "truncated": doc["truncated"]}


SYNC_BATCH_OPS, SYNC_BATCH_BYTES = 50, 60_000  # a `db_write` holds at most 50 ops; the bytes keep one call small enough to pass through a conversation


def entry_hash(row):
    return hashlib.sha1(json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:10]


def sync_plan(repo, have, out_dir, seed=False, bundles=None):
    """The entries of the wiki and the architecture that differ from the last sync (`have`: the `meta/sync` document, its `entries` `{"<kind>/<id>": "<hash>.<stamp>"}`).
    Each changed entry is one small database document `<repo>~<id>~<stamp>` (of `kind` `<kind>-entry`, so a page that predates them ignores it; a new id every time: no version to read, the page keeps the latest `at` of an id),
    a removed one a `deleted` document; the document an entry replaces is deleted in a `prune` batch (a created document has version 1). With `seed`, no entry
    document: the whole bundle as the page's `data/<kind>-<n>.json` files, the base the documents overlay, and every earlier document pruned."""
    at = now_iso()
    old = (have or {}).get("entries") or {}
    stamp_of = lambda value: value.split(".", 1)[1] if "." in value else ""
    current, rows_by_kind = {}, {}
    for kind, bundle in (bundles or (("wiki", Wiki()), ("architecture", Architecture()))):
        try:
            doc = bundle.snapshot()
        except Refused:
            continue  # the module is off or the folder absent: its entries count as removed
        apps = doc.get("apps")
        rows = [dict(r, app_map=apps) if r.get("type") == "OVERVIEW" and isinstance(apps, dict) else r for r in doc["entries"]]
        rows_by_kind[kind] = {**doc, "repo": repo, "at": at, "entries": rows}
        for row in rows:
            current[f"{kind}/{row['id']}"] = (kind, row, entry_hash(row))
    prefix = (repo or "local").replace("/", "__")
    stamp = re.sub(r"\D", "", at)
    doc_path = lambda key, tag: f"{key.split('/', 1)[0]}/{prefix}~{key.split('/', 1)[1]}~{tag}"
    entries = {}
    for key, (kind, row, digest) in current.items():
        entries[key] = f"{digest}." if seed else (f"{digest}.{stamp}{digest[:4]}" if old.get(key, "").split(".")[0] != digest else old[key])
    meta = {"repo": repo, "at": at, "entries": entries}
    if len(json.dumps(meta, separators=(",", ":")).encode()) > SNAPSHOT_MAX_BYTES:
        raise Refused({"ok": False, "reason": "sync-too-large", "entries": len(entries), "hint": "meta/sync holds one line per entry in one document"})
    answer = {"ok": True, "repo": repo, "at": at, "total": len(current), "full": not old}
    os.makedirs(out_dir, exist_ok=True)

    def write_batches(ops, name):
        batches, chunk, used = [], [], 0
        for op in ops + [None]:
            cost = len(json.dumps(op, ensure_ascii=False, separators=(",", ":")).encode()) if op else 0
            if op is None or (chunk and (len(chunk) >= SYNC_BATCH_OPS or used + cost > SYNC_BATCH_BYTES)):
                if chunk:
                    path = os.path.join(out_dir, f"{name}-{len(batches) + 1}.json")
                    with open(path, "w", encoding="utf-8") as handle:
                        json.dump({"ops": chunk}, handle, ensure_ascii=False, separators=(",", ":"))
                    batches.append({"file": path, "ops": len(chunk), "bytes": os.path.getsize(path)})
                chunk, used = [], 0
            if op is not None:
                chunk.append(op)
                used += cost
        return batches

    superseded = [k for k in old if stamp_of(old[k]) and (seed or k not in current or old[k].split(".")[0] != entries[k].split(".")[0])]
    prune = [{"op": "delete", "path": doc_path(k, stamp_of(old[k])), "ifVersion": 1} for k in superseded]
    meta_file = os.path.join(out_dir, "sync-meta.json")
    if seed or any(old.get(k) != v for k, v in entries.items()) or len(old) != len(entries):  # `meta/sync` is rewritten only when an entry moved
        with open(meta_file, "w", encoding="utf-8") as handle:
            json.dump(meta, handle, ensure_ascii=False, separators=(",", ":"))
    else:
        meta_file = None
    if seed:
        files = []
        for doc in rows_by_kind.values():
            files += write_snapshot_files(doc, out_dir)["files"]
        return {**answer, "files": files, "changed": len(current), "deleted": 0, "batches": [], "prune": write_batches(prune, "prune"), "meta_file": meta_file}
    ops = [{"op": "set", "path": doc_path(key, entries[key].split(".", 1)[1]), "data": {"kind": f"{kind}-entry", "repo": repo, "id": row["id"], "at": at, "entry": row}}
           for key, (kind, row, digest) in current.items() if old.get(key, "").split(".")[0] != digest]
    gone = [k for k in old if k not in current]
    ops += [{"op": "set", "path": doc_path(k, f"{stamp}gone"), "data": {"kind": f"{k.split('/', 1)[0]}-entry", "repo": repo, "id": k.split("/", 1)[1], "at": at, "deleted": True}} for k in gone]
    return {**answer, "changed": len(ops) - len(gone), "deleted": len(gone), "batches": write_batches(ops, "sync"), "prune": write_batches(prune, "prune"), **({"meta_file": meta_file} if meta_file else {})}

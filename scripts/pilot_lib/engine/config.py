"""The project's configuration and modules: `.pilot/state.json`."""
import hashlib
import datetime
import json
import os
import re
from pilot_lib import checks as pilot_checks
from .constants import MODULES, STATE_PATH, split_csv
from .shell import Refused


def read_modules(path=STATE_PATH):
    """The project's optional modules, from `.pilot/state.json`: {"wiki": True, ...}; {} when the file
    or the field is absent (a project from before modules has none enabled)."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    modules = data.get("modules") if isinstance(data, dict) else None
    return {k: bool(v) for k, v in modules.items()} if isinstance(modules, dict) else {}


DEFAULT_LANGUAGE = "en"
# a few of the commonest function words per language: enough to tell which of the two a paragraph is written in
LANG_WORDS = {
    "en": frozenset("the of and to in is are for with that this on be as by it from at or an not can when each".split()),
    "fr": frozenset("le la les des du de et en est un une pour avec que qui dans sur par au aux ce cette ne pas ou chaque quand".split()),
}


STATE_KEYS = ("pilotInitialized", "pilotInitializedAt", "pilotVersion", "modules", "dashboardUrl",
              "repo")  # written by init/update/dashboard, besides CONFIG_KEYS; any other key is reported by `doctor` as obsolete
CONFIG_KEYS = ("projectName", "language", "dashboardUrl", "commands", "appCommands", "executant", "gate", "critical_paths", "smart")  # what `config` may write
COMMAND_KEYS = pilot_checks.COMMAND_KEYS


def config_value(key, path=STATE_PATH):
    """A dotted key of `.pilot/state.json` (`commands.test`), or None."""
    try:
        with open(path, encoding="utf-8") as handle:
            node = json.load(handle)
    except (OSError, ValueError):
        return None
    for part in key.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    return node


def config_set(key, value, path=STATE_PATH):
    """Write one dotted key of `.pilot/state.json`, leaving everything else alone. `commands.<name>` takes a shell command, `appCommands.<app>.<name>` one for an app of the overview."""
    head, _, tail = key.partition(".")
    app, _, name = tail.rpartition(".") if head == "appCommands" else ("", "", tail)
    if head not in CONFIG_KEYS or (head == "commands" and tail not in COMMAND_KEYS) or (head == "appCommands" and (name not in pilot_checks.PER_APP_KEYS or not re.fullmatch(pilot_checks.APP_RE, app))):
        raise Refused({"ok": False, "reason": "unknown-key", "allowed": list(CONFIG_KEYS), "commands": list(COMMAND_KEYS), "appCommands": list(pilot_checks.PER_APP_KEYS)})
    if head == "gate" and (tail or value not in pilot_checks.GATE_MODES):
        raise Refused({"ok": False, "reason": "bad-value", "key": key, "allowed": {"gate": list(pilot_checks.GATE_MODES)}})
    if head == "smart" and (tail not in ("requirements", "tickets") or not str(value).isdigit()):
        raise Refused({"ok": False, "reason": "bad-value", "key": key, "allowed": {"smart.requirements": "a number", "smart.tickets": "a number"}})
    if head == "critical_paths":
        value = split_csv(value) if isinstance(value, str) else value
    if head == "executant" and value not in ("ai", "human"):
        raise Refused({"ok": False, "reason": "bad-value", "key": head, "allowed": ["ai", "human"]})
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        data = {}
    if app:
        data.setdefault(head, {}).setdefault(app, {})[name] = value
    elif tail:
        data.setdefault(head, {})[tail] = int(value) if head == "smart" else value
    else:
        data[head] = value
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    return {"ok": True, "key": key, "value": value}


def read_language(path=STATE_PATH):
    """The language of the project's wiki and architecture text, from `.pilot/state.json` (`language`, an ISO code such as
    "fr"); English when the file or the field is absent."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return DEFAULT_LANGUAGE
    value = data.get("language") if isinstance(data, dict) else None
    return value.strip().lower() if isinstance(value, str) and value.strip() else DEFAULT_LANGUAGE


def detect_language(text):
    """`en` or `fr` when the text clearly is one of them, else None (too short, mixed, or another language)."""
    words = re.findall(r"[a-zà-ÿ]+", text.lower())
    scores = {lang: sum(1 for w in words if w in vocab) for lang, vocab in LANG_WORDS.items()}
    best, other = sorted(scores, key=scores.get, reverse=True)
    if scores[best] >= 4 and scores[best] > 2 * scores[other]:
        return best
    return None


def module_registry(modules):
    """Every known module with whether it is on, what it needs, its skills and its first-use command."""
    return {name: {"enabled": bool(modules.get(name)), "requires": meta["requires"], "skills": meta["skills"],
                   "use": meta["use"]} for name, meta in MODULES.items()}


def state_modules(path=STATE_PATH):
    """The `modules` field of `.pilot/state.json` as it stands, or None when the file or the field is absent
    (a project from before modules: the dashboard then shows every tab)."""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    modules = data.get("modules") if isinstance(data, dict) else None
    return {k: bool(v) for k, v in modules.items()} if isinstance(modules, dict) else None


def set_module(name, enabled, path=STATE_PATH, with_requires=False):
    """Turn a module on or off in `.pilot/state.json`, leaving every other field alone. Turning one on needs
    the modules it requires to be on (`with_requires` turns them on too); turning one off is refused while an
    enabled module requires it."""
    if name not in MODULES:
        raise Refused({"ok": False, "reason": "unknown-module", "expected": list(MODULES)})
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        raise Refused({"ok": False, "reason": "no-state", "hint": "run /pilot-init"})
    modules = data.get("modules") if isinstance(data.get("modules"), dict) else {}
    if enabled:
        pending, missing = [name], []
        while pending:
            for needed in MODULES[pending.pop()]["requires"]:
                if not modules.get(needed) and needed not in missing:
                    missing.append(needed)
                    pending.append(needed)
        if missing and not with_requires:
            raise Refused({"ok": False, "reason": "requires", "missing": missing,
                           "hint": "--with-requires turns them on too"})
        for needed in missing:
            modules[needed] = True
    else:
        by = [n for n, meta in MODULES.items() if modules.get(n) and name in meta["requires"]]
        if by:
            raise Refused({"ok": False, "reason": "required-by", "by": by})
    modules[name] = bool(enabled)
    data["modules"] = modules
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return {"ok": True, "modules": {k: bool(v) for k, v in modules.items()}}


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


HUMAN_WAITS = {"human-gate": "gate", "human-start": "input", "human-optional": "discussion"}  # step kind -> what the run awaits there


def read_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def project_hash(doc):
    """The hash of a `project` document without its time: what tells the cockpit's configuration changed."""
    return hashlib.sha256(json.dumps({k: v for k, v in doc.items() if k != "at"}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

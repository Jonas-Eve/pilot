"""What a check is given, and the arguments it refuses."""
import json
import os
import subprocess
from .validators import parse_document, read_doc


# ---- context -------------------------------------------------------------------------------------------
class BadArg(Exception):
    """A check argument that cannot be read or parsed: `run_check` turns it into a `bad-arg` refusal."""

    def __init__(self, arg, detail):
        super().__init__(arg, detail)
        self.arg, self.detail = arg, detail


class Ctx:
    """What a check may read. `args` are the `--arg key=value` of the command; `run` is the run record's data and `record` the whole record (when given)."""

    def __init__(self, args=None, root=".", run=None, machine=None, record=None):
        self.args, self.root, self.run, self.machine, self.record = args or {}, root, run or {}, machine, record or {}

    def need(self, key):
        if key not in self.args:
            raise KeyError(key)
        return self.args[key]

    def path(self, key):
        return os.path.join(self.root, self.need(key))

    def doc(self, key):
        try:
            return read_doc(self.path(key))
        except (OSError, ValueError) as err:
            raise BadArg(key, str(err)[:200])

    def previous(self, key, ref="origin/main"):
        """The parsed document as `ref` has it, or None when it did not exist there."""
        out = subprocess.run(["git", "show", f"{ref}:{self.need(key)}"], cwd=self.root, capture_output=True, text=True)
        return parse_document(out.stdout) if out.returncode == 0 else None

    def json(self, key):
        """A JSON argument: inline JSON when it starts with `{` or `[`, else the path of a JSON file."""
        value = self.need(key)
        try:
            if value.lstrip().startswith(("{", "[")):
                return json.loads(value)
            with open(self.path(key), encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError) as err:
            raise BadArg(key, str(err)[:200])

    def ticket(self, number):
        return self.machine.gh.get_issue(int(number)) if self.machine else None


def contrast(fg, bg):
    """WCAG contrast ratio of two #rgb / #rrggbb colors."""
    def lum(c):
        c = c.lstrip("#")
        c = "".join(ch * 2 for ch in c) if len(c) == 3 else c
        out = []
        for i in (0, 2, 4):
            v = int(c[i:i + 2], 16) / 255
            out.append(v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4)
        return 0.2126 * out[0] + 0.7152 * out[1] + 0.0722 * out[2]
    a, b = sorted((lum(fg), lum(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def has_cycle(edges):
    """Whether a {node: [nodes it depends on]} graph has a cycle."""
    state = {}

    def visit(n):
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        if any(visit(m) for m in edges.get(n, []) if m in edges):
            return True
        state[n] = 2
        return False
    return any(visit(n) for n in edges)

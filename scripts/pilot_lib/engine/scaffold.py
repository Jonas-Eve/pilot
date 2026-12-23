"""Creating a component from its template."""
import os
from pilot_lib import checks as pilot_checks
from .shell import Refused


def scaffold(component, name, components, root="."):
    """Copy the `*.tmpl` files of `templates/<component>/` over the project, `{{name}}` (snake_case) and `{{Name}}` (PascalCase) replaced in paths and contents. All or nothing: an existing file refuses the whole copy."""
    if component not in components:
        raise Refused({"ok": False, "reason": "unknown-component", "component": component, "components": sorted(components)})
    if not pilot_checks.COMPONENT_NAME.fullmatch(name):
        raise Refused({"ok": False, "reason": "bad-name", "name": name, "hint": "snake_case: lowercase letters and digits, words joined by _"})
    base = os.path.join(root, "templates", component)
    sources = pilot_checks.template_files(root, component)
    if not sources:
        raise Refused({"ok": False, "reason": "no-template", "component": component, "hint": f"no file in templates/{component}/: follow the entry's steps by hand"})
    out = {}
    for source in sources:
        try:
            with open(os.path.join(base, source + ".tmpl"), encoding="utf-8") as handle:
                out[pilot_checks.fill_name(source, name)] = pilot_checks.fill_name(handle.read(), name)
        except UnicodeDecodeError:
            raise Refused({"ok": False, "reason": "template-not-text", "file": f"templates/{component}/{source}.tmpl"})
    taken = [p for p in out if os.path.exists(os.path.join(root, p))]
    if taken:
        raise Refused({"ok": False, "reason": "file-exists", "files": taken, "missing": [p for p in out if p not in taken]})
    for path, text in out.items():
        target = os.path.join(root, path)
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(text)
    return {"ok": True, "component": component, "files": sorted(out)}

"""The engine of `pilot.py`, one module per concern (each imports what it uses); the names of all of them are also served here, so `pilot.<name>` (the entry point `pilot.py`) reaches any function."""
import importlib
import pkgutil

for _info in sorted(pkgutil.iter_modules(__path__), key=lambda i: i.name):
    _module = importlib.import_module("." + _info.name, __name__)
    for _name, _value in vars(_module).items():
        if not _name.startswith("__"):
            globals().setdefault(_name, _value)

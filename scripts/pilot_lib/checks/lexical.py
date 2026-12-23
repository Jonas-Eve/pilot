"""Lexical comparisons and path globs: the checks that stand in for subjective judge questions."""
import html.parser
from fnmatch import fnmatch
import re


# ---- lexical comparisons: the checks that stand in for subjective judge questions (their choices: docs/judge-questions.md) ----
STOP_WORDS = frozenset("""le la les un une des du de et ou au aux en dans sur pour par avec ce cet cette ces sa son ses qui que dont est sont
être été il elle ils elles on se the an of to in on for by with and or is are be been it its this that these those as at from if then than""".split())
TOKEN_MIN = 3
STEM_MIN = 4
STEM_PLURALS = ("es", "s")
STEM_SUFFIXES = ("ation", "ively", "ment", "ive", "ing", "ed", "ly")
RESTATE_JACCARD = 0.8
INTENT_COVERAGE = 0.7
PERSONA_JACCARD = 0.8
PRESCRIPTIVE = (r"\b(?:va|vont|doit|doivent|devra|devront)\s+(?:cliquer|taper|appuyer|ouvrir|saisir|sélectionner|choisir)\b",
                r"\b(?:will|must|should|shall)\s+(?:click|tap|press|open|type|enter|select|choose)\b")
PRESCRIPTIVE_START = r"(?:click|tap|press|cliquez|appuyez|tapez|ouvrez|saisissez|sélectionnez|choisissez)\b"


def stem(word):
    """The word without a plural `es`/`s` (never `s` after an `s`), then without the first of `STEM_SUFFIXES` that leaves a stem of at least `STEM_MIN` letters, then without a final `e` when
    at least `STEM_MIN` letters remain."""
    for group in (STEM_PLURALS, STEM_SUFFIXES):
        for suffix in group:
            if word.endswith(suffix) and len(word) - len(suffix) >= STEM_MIN and not (group is STEM_PLURALS and word.endswith("ss")):
                word = word[:-len(suffix)]
                break
    return word[:-1] if word.endswith("e") and len(word) - 1 >= STEM_MIN else word


def tokens(text):
    """The set of content words of a text: lowercase, at least `TOKEN_MIN` letters, without the French and English stop words, stemmed by `stem`."""
    return {stem(w) for w in re.findall(r"[^\W_]+", text.lower()) if len(w) >= TOKEN_MIN and w not in STOP_WORDS}


def norm(text):
    return " ".join(re.findall(r"[^\W_]+", text.lower()))


class _Screens(html.parser.HTMLParser):
    """The `data-screen` elements of a page, each with whether a `data-parcours` marker sits on it or inside it."""
    VOID = frozenset("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self):
        super().__init__()
        self.stack, self.screens = [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        screen = {"name": a["data-screen"], "marked": "data-parcours" in a} if a.get("data-screen") else None
        if screen:
            self.screens.append(screen)
        if "data-parcours" in a:
            for _tag, open_screen in self.stack:
                if open_screen:
                    open_screen["marked"] = True
        if tag not in self.VOID:
            self.stack.append((tag, screen))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def screens_without_parcours(page):
    """The names of the screens no parcours crosses: no `data-parcours` marker on or inside the screen, and its name quoted nowhere else in the page (nothing links to it)."""
    parser = _Screens()
    parser.feed(page)
    return [s["name"] for s in parser.screens
            if not s["marked"] and len(re.findall(r"[\"']" + re.escape(s["name"]) + r"[\"']", page)) <= 1]


def glob_prefix(pattern):
    return re.split(r"[*?\[]", pattern, maxsplit=1)[0].rstrip("/")


WHOLE_PROJECT = "**"  # a guideline's `applies_to` is a path glob: the whole repository
WHOLE_PROJECT_TERMS = {"project", "repo", "repository", "all", "global", "everything"}  # what a version 13 ADR wrote for "binds the whole project": a scope word, not a path


TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|__mocks__|mocks?|fixtures?|e2e|specs?|tests-[\w-]+)(/|$)|(^|/)(test_[^/]*|[^/]*_test\.\w+|[^/]*\.(test|spec)\.\w+|conftest\.py)$")


def is_test_path(path):
    """A test, mock or fixture file: always within a ticket's scope (a new method on a port breaks every double of it, which no plan can list), never the spec, the docs or an e2e test (an e2e ticket lists its own)."""
    return (not path.startswith(("changes/", "wiki/", "architecture/")) and not path.endswith(".md") and not re.search(r"(^|/)([\w.-]*e2e[\w.-]*|playwright|specs?)(/|$)", path)
            and bool(TEST_PATH.search(path)))


COMPONENT_NAME = re.compile(r"[a-z][a-z0-9]*(_[a-z0-9]+)*")


def fill_name(text, name):
    """`{{name}}` (snake_case) and `{{Name}}` (PascalCase) replaced."""
    return text.replace("{{name}}", name).replace("{{Name}}", "".join(word.capitalize() for word in name.split("_")))


def path_allowed(path, globs):
    """A file is within a ticket's `allowed_paths`."""
    return any(fnmatch(path, g) or (g.endswith("/**") and path.startswith(g[:-2])) for g in globs)


def globs_overlap(a, b):
    """Whether two path globs may name the same file: one's literal directory prefix contains the other's (conservative)."""
    pa, pb = glob_prefix(a), glob_prefix(b)
    return pa.startswith(pb) or pb.startswith(pa)

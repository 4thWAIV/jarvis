"""Ignore files: the one reader of `.gitignore` and `.deniceignore`.

Two files, at any level of an indexed folder, each applying to its folder
and below, as git does. `.gitignore` is read in every folder, repository or
not (JARVIS no longer asks `git`). A line of `.gitignore` is a pattern in
git's documented pattern rules and counts as `-all`. `.deniceignore` is
`.gitattributes`-style: a pattern, then store switches:

    -index    the file's text is not read (found by words)
    -vectors  read and found by words, not by meaning
    -graph    no links and no code symbols
    -all      every store (a bare pattern means -all)
    +index, +vectors, +graph, +all   bring one back

`!pattern` is git's negation (it brings back every store, but never a file
whose folder is ignored: git's rule). A `+` switch is unconditional, so a
`.deniceignore` can bring a file back out of an ignored folder.

Which line wins: the later and the deeper, per store. The default file that
ships with JARVIS (`default.deniceignore`) is read first, as if at the top of
every root, like git's global excludes; then, folder by folder from the root
down, `.gitignore` and then `.deniceignore`; within a file, line by line.

What no ignore file can change is `repo_read.sensitive_reason`; the caller
applies it before asking here (see `knowledge_content.skipper`).

Patterns are written to git's gitignore(5): blank lines and `#` comments,
`\\#` and `\\!` escapes, unescaped trailing spaces dropped, a trailing `/`
for folders only, a slash anywhere else anchors the pattern to its file's
folder, `*` `?` and `[...]` never cross a `/`, `**/` any folders, `/**`
everything inside, `/**/` zero or more folders. Matching is case sensitive.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Optional

log = logging.getLogger("jarvis.ignore_rules")

GIT_FILE = ".gitignore"
DENICE_FILE = ".deniceignore"
FILES = (GIT_FILE, DENICE_FILE)       # read in this order in each folder
STORES = ("index", "vectors", "graph")
DEFAULT_FILE = Path(__file__).with_name("default.deniceignore")
FILE_MAX_BYTES = 1 << 20


class Stores(NamedTuple):
    """Which stores keep a file (True: kept)."""
    index: bool = True
    vectors: bool = True
    graph: bool = True

    @property
    def nothing(self) -> bool:
        return not (self.index or self.vectors or self.graph)


KEPT = Stores()


# ── patterns ─────────────────────────────────────────────────────────────

_POSIX = {"alpha": "a-zA-Z", "digit": "0-9", "alnum": "a-zA-Z0-9", "upper": "A-Z", "lower": "a-z",
          "space": " \\t\\n\\r\\f\\v", "blank": " \\t", "punct": "!-/:-@\\[-`{-~", "xdigit": "0-9a-fA-F",
          "word": "a-zA-Z0-9_", "cntrl": "\\x00-\\x1f\\x7f", "print": " -~", "graph": "!-~"}


def _class(pattern: str, i: int) -> tuple[Optional[str], int]:
    """A `[...]` starting at `pattern[i]`: its regex and where it ends, or
    (None, i) when it never closes (then `[` is itself)."""
    j = i + 1
    negate = j < len(pattern) and pattern[j] in "!^"
    if negate:
        j += 1
    body = ""
    first = True
    while j < len(pattern):
        c = pattern[j]
        if c == "]" and not first:
            inner = body or ""
            return (f"[^/{inner}]" if negate else f"[{inner}]"), j + 1
        first = False
        if c == "[" and pattern.startswith("[:", j):
            end = pattern.find(":]", j + 2)
            if end > 0 and pattern[j + 2:end] in _POSIX:
                body += _POSIX[pattern[j + 2:end]]
                j = end + 2
                continue
        if c == "\\" and j + 1 < len(pattern):
            body += re.escape(pattern[j + 1])
            j += 2
            continue
        if c == "-" and body and j + 1 < len(pattern) and pattern[j + 1] != "]":
            body += "-"
        elif c in "^-\\[]":
            body += "\\" + c
        else:
            body += re.escape(c)
        j += 1
    return None, i


def _regex(pattern: str, anchored: bool) -> str:
    out = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            j = i
            while j < n and pattern[j] == "*":
                j += 1
            stars = j - i
            at_start = i == 0 or pattern[i - 1] == "/"
            at_end = j == n or pattern[j] == "/"
            if stars >= 2 and at_start and at_end and anchored:
                if j == n:                                    # trailing "/**" (or all of "**")
                    out.append(".*" if i == 0 else ".*")
                    i = j
                else:                                         # "**/"
                    out.append("(?:.*/)?")
                    i = j + 1
                continue
            out.append("[^/]*")
            i = j
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            found, end = _class(pattern, i)
            if found is None:
                out.append(re.escape(c))
                i += 1
            else:
                out.append(found)
                i = end
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 2
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def _strip_trailing_space(text: str) -> str:
    end = len(text)
    while end > 0 and text[end - 1] == " " and not (end > 1 and text[end - 2] == "\\"):
        end -= 1
    return text[:end]


@dataclass(frozen=True)
class Rule:
    base: str                         # the folder of the file the line is in, relative to the root
    regex: "re.Pattern[str]"
    anchored: bool
    dir_only: bool
    effects: tuple                    # ((store, kept), ...) in the line's order
    unconditional: bool               # a "+" switch: beats an ignored folder
    literal: Optional[str]            # the one name it matches, when it is a plain name
    prefix: tuple = ()                # an anchored pattern's leading plain folder names
    order: int = 0
    source: str = ""

    def matches(self, path: str, name: str, is_dir: bool) -> bool:
        if self.dir_only and not is_dir:
            return False
        if self.anchored:
            sub = path[len(self.base) + 1:] if self.base else path
            return self.regex.fullmatch(sub) is not None
        return self.regex.fullmatch(name) is not None

    def could_reach_below(self, folder: str) -> bool:
        """Whether this rule could match something inside `folder`."""
        if not self.anchored:
            return True
        sub = folder[len(self.base) + 1:] if self.base else folder
        parts = sub.split("/") if sub else []
        k = min(len(parts), len(self.prefix))
        return list(self.prefix[:k]) == parts[:k]


def compile_pattern(text: str, base: str = "") -> Optional[tuple[str, bool, bool, bool, Optional[str], tuple]]:
    """A pattern as gitignore(5) reads it, without its `!`: (regex source,
    anchored, dir_only, ...). None for a pattern that is nothing."""
    text = _strip_trailing_space(text)
    dir_only = text.endswith("/")
    if dir_only:
        text = text[:-1]
    if not text:
        return None
    anchored = "/" in text
    if text.startswith("/"):
        text = text[1:]
        if not text:
            return None
    prefix = []
    if anchored:
        for part in text.split("/"):
            if re.search(r"[*?\[\\]", part):
                break
            prefix.append(part)
    plain = None if anchored or re.search(r"[*?\[\\]", text) else text
    return _regex(text, anchored), anchored, dir_only, plain, tuple(prefix)


def parse_switches(tokens: list[str]) -> Optional[tuple[tuple, bool]]:
    """((store, kept), ...) and whether any is a `+`, or None when a token is
    not a switch."""
    effects: list[tuple[str, bool]] = []
    plus = False
    for token in tokens:
        m = re.fullmatch(r"([+-])(index|vectors|graph|all)", token)
        if m is None:
            return None
        kept = m.group(1) == "+"
        plus = plus or kept
        for store in (STORES if m.group(2) == "all" else (m.group(2),)):
            effects.append((store, kept))
    return tuple(effects), plus


_TOKEN = re.compile(r"(?:\\.|\S)+")


def parse(text: str, *, base: str = "", denice: bool, source: str = "",
          order: int = 0) -> tuple[list[Rule], list[str]]:
    """The rules of one file's text, in order, and a sentence for each line
    that is not one (skipped, never fatal)."""
    rules: list[Rule] = []
    problems: list[str] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r")
        if not line.strip() or line.startswith("#"):
            continue
        if denice:
            tokens = _TOKEN.findall(line)
            pattern, switches = tokens[0], tokens[1:]
        else:
            pattern, switches = line, []
        negated = pattern.startswith("!")
        if negated:
            pattern = pattern[1:]
        if denice and not negated and switches:
            parsed = parse_switches(switches)
            if parsed is None:
                problems.append(f"{source or 'ignore file'} line {number}: not a switch in {switches}")
                continue
            effects, plus = parsed
        elif denice and switches:
            problems.append(f"{source or 'ignore file'} line {number}: a ! line takes no switches")
            continue
        else:
            effects = tuple((s, negated) for s in STORES)
            plus = False
        compiled = compile_pattern(pattern, base)
        if compiled is None:
            continue
        source_re, anchored, dir_only, plain, prefix = compiled
        try:
            regex = re.compile(source_re, re.DOTALL)
        except re.error:
            problems.append(f"{source or 'ignore file'} line {number}: the pattern does not compile")
            continue
        rules.append(Rule(base, regex, anchored, dir_only, effects, plus, plain, prefix,
                          order + len(rules), f"{source}:{number}"))
    return rules, problems


# ── a folder's rules, and the state they give ────────────────────────────

class Scope:
    """The rules in force in one folder: its ancestors' and its own, indexed
    for quick matching, and what the rules (not an ancestor) have for each
    store, in order."""

    def __init__(self, rules: tuple[Rule, ...]) -> None:
        self.rules = rules
        self.by_name: dict[str, list[Rule]] = {}
        self.patterns: list[Rule] = []
        for r in rules:
            if r.literal is not None:
                self.by_name.setdefault(r.literal, []).append(r)
            else:
                self.patterns.append(r)
        self.reinclude = tuple(r for r in rules if r.unconditional
                               and any(s == "index" and kept for s, kept in r.effects))

    def with_more(self, more: list[Rule]) -> "Scope":
        return Scope(self.rules + tuple(more)) if more else self

    def last(self, path: str, name: str, is_dir: bool) -> dict[str, Rule]:
        """For each store, the last rule that matches and touches it."""
        best: dict[str, Rule] = {}
        for r in self.by_name.get(name, ()):
            if r.matches(path, name, is_dir):
                _note(best, r)
        for r in self.patterns:
            if r.matches(path, name, is_dir):
                _note(best, r)
        return best


def _note(best: dict[str, Rule], rule: Rule) -> None:
    for store, _ in rule.effects:
        held = best.get(store)
        if held is None or rule.order > held.order:
            best[store] = rule


def _kept_by(rule: Rule, store: str) -> bool:
    kept = True
    for s, k in rule.effects:
        if s == store:
            kept = k                    # within a line, the later switch wins
    return kept


def _state(best: dict[str, Rule], parent: Stores) -> Stores:
    out = []
    for store, parent_kept in zip(STORES, parent):
        rule = best.get(store)
        if rule is None:
            out.append(parent_kept)
            continue
        kept = _kept_by(rule, store)
        if kept and not parent_kept and not rule.unconditional:
            kept = False                # git: a file in an ignored folder cannot be brought back by "!"
        out.append(kept)
    return Stores(*out)


def default_rules() -> list[Rule]:
    try:
        text = DEFAULT_FILE.read_text(encoding="utf-8")
    except OSError as e:
        log.warning("the default .deniceignore could not be read: %s", e)
        return []
    rules, problems = parse(text, denice=True, source="default.deniceignore")
    for p in problems:
        log.warning("%s", p)
    return rules


class Ignores:
    """What the ignore files say about the paths under one root. `reader`
    gives a file's text by its path relative to the root (None when there is
    none); it is asked once per folder. Make a new one to read the files
    again: a scan does, and an event does at most every minute."""

    def __init__(self, reader, defaults: Optional[list[Rule]] = None) -> None:
        self._read = reader
        base = default_rules() if defaults is None else defaults
        self._defaults = Scope(tuple(base))
        self._scopes: dict[str, Scope] = {}
        self._order = len(base)
        self._states: dict[str, Stores] = {"": KEPT}
        self.problems: list[str] = []
        self.files: dict[str, tuple] = {}      # ignore file -> its rules read, for the proof

    def _scope(self, folder: str) -> Scope:
        held = self._scopes.get(folder)
        if held is not None:
            return held
        parent = folder.rsplit("/", 1)[0] if "/" in folder else ""
        scope = self._scope(parent) if folder else self._defaults
        more: list[Rule] = []
        for name in FILES:
            rel = f"{folder}/{name}" if folder else name
            text = self._read(rel)
            if text is None:
                continue
            rules, problems = parse(text, base=folder, denice=name == DENICE_FILE, source=rel, order=self._order)
            self._order += len(rules) + 1
            more += rules
            self.problems += problems
        scope = scope.with_more(more)
        self._scopes[folder] = scope
        return scope

    def stores(self, rel: str, is_dir: bool = False) -> Stores:
        """Which stores keep this path (relative to the root, '/'-joined).
        Walks down from the root, as git does: what a folder's rules give it
        its contents have, unless a nearer rule says otherwise."""
        state = self._state_of_folder(rel.rsplit("/", 1)[0] if "/" in rel else "")
        name = rel.rsplit("/", 1)[-1]
        folder = rel.rsplit("/", 1)[0] if "/" in rel else ""
        best = self._scope(folder).last(rel, name, is_dir)
        return _state(best, state)

    def _state_of_folder(self, folder: str) -> Stores:
        held = self._states.get(folder)
        if held is not None:
            return held
        parent, _, name = folder.rpartition("/")
        state = _state(self._scope(parent).last(folder, name, True), self._state_of_folder(parent))
        self._states[folder] = state
        return state

    def prunes(self, rel: str) -> bool:
        """Whether the walk need not enter this folder: it is not kept for
        indexing and no `+index` line could bring anything in it back."""
        if self.stores(rel, True).index:
            return False
        scope = self._scope(rel.rsplit("/", 1)[0] if "/" in rel else "")
        return not any(r.could_reach_below(rel) for r in scope.reinclude)


def file_reader(root: str):
    """A `reader` over a folder on disk: files read with no link followed,
    at most FILE_MAX_BYTES."""
    from jarvis import folder_readers
    import os

    def read(rel: str) -> Optional[str]:
        try:
            with folder_readers.opened_file(Path(root), Path(rel)) as (fd, info):
                if info.st_size > FILE_MAX_BYTES:
                    return None
                chunks = []
                while True:
                    chunk = os.read(fd, 1 << 16)
                    if not chunk:
                        break
                    chunks.append(chunk)
                return b"".join(chunks).decode("utf-8", errors="replace")
        except (folder_readers.FolderError, OSError):
            return None
    return read


def for_root(root: str) -> Ignores:
    return Ignores(file_reader(root))


# ── JARVIS's own folders ─────────────────────────────────────────────────

# A package run's folder is `<work>/<item>/packages/<package>/runs/<run>/`, or
# `<package root>/<package>/runs/<run>/` for a package with no Work item
# (`package_jobs.folder_of`). The rule for what a run folder does not index
# is written once at the top of each of those two roots, as patterns that name
# the run folders, never in the folders themselves.
_RUN_LINES = (
    "*.json", "*.jsonl", "deck.js", "deck.css", "presentation.js",
    "presentation.css", "presentation-data.js", "deck-data.js", "decide.py")
_RUN_HEAD = """\
# Written by JARVIS. The patterns name every package run's folder.
# The program's own output and the copies of JARVIS's renderer a built deck
# carries are not the run's words: no store reads them. The Markdown and the
# YAML script and outline are kept.
"""


def _run_rules(under: str) -> str:
    return _RUN_HEAD + "".join(f"{under}**/{name} -all\n" for name in _RUN_LINES)


# `data/work`: <item>/packages/<package>/runs/<run>/; `data/package`:
# <package>/runs/<run>/.
WORK_ROOT = _run_rules("*/packages/*/runs/*/")
PACKAGE_ROOT = _run_rules("*/runs/*/")

# The file JARVIS wrote in each run folder before the root files; recognised
# by its exact text and removed (`remove_own`).
RUN_FOLDER = """\
# Written by JARVIS. This folder is one package run's.
# The program's own output and the copies of JARVIS's renderer a built deck
# carries are not the run's words: no store reads them. The Markdown and the
# YAML script and outline are kept.
*.json -all
*.jsonl -all
deck.js -all
deck.css -all
presentation.js -all
presentation.css -all
presentation-data.js -all
deck-data.js -all
decide.py -all
"""

BY_WORDS = """\
# Written by JARVIS. What is kept here is found by its words, not embedded
# by meaning.
* -vectors
"""


def write_own(folder: Path, text: str) -> bool:
    """Make `folder`'s `.deniceignore` where it has none (a person's edit is
    never overwritten). Whether it was written."""
    target = Path(folder) / DENICE_FILE
    try:
        if target.exists() or target.is_symlink():
            return False
        target.write_text(text, encoding="utf-8")
        return True
    except OSError as e:
        log.warning("%s could not be written: %s", target, e)
        return False


def keep_current(folder: Path, text: str, past: tuple[str, ...] = ()) -> bool:
    """Make `folder`'s `.deniceignore` `text` where it has none, or where it
    is one JARVIS wrote earlier (exactly one of `past`). A person's edit is
    never touched. Whether it was written."""
    target = Path(folder) / DENICE_FILE
    try:
        if target.is_symlink():
            return False
        if target.exists():
            old = target.read_text(encoding="utf-8", errors="replace")
            if old == text or old not in past:
                return False
        target.write_text(text, encoding="utf-8")
        return True
    except OSError as e:
        log.warning("%s could not be written: %s", target, e)
        return False


def remove_own(folder: Path, text: str) -> bool:
    """Remove `folder`'s `.deniceignore` when it is exactly `text`, JARVIS's
    own; any other is a person's and stays. Whether it was removed."""
    target = Path(folder) / DENICE_FILE
    try:
        if target.is_symlink() or not target.is_file():
            return False
        if target.read_text(encoding="utf-8", errors="replace") != text:
            return False
        target.unlink()
        return True
    except OSError as e:
        log.warning("%s could not be removed: %s", target, e)
        return False

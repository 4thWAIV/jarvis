"""The ignore files' reader (jarvis/ignore_rules.py): its gitignore rules
against git's own answer on a fixture tree, the .deniceignore switches, and
which line wins."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from jarvis import ignore_rules
from jarvis.ignore_rules import Ignores, Stores, file_reader

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

TREE = {
    ".gitignore": """\
# comments and blank lines are skipped

*.log
!keep.log
/top.txt
doc/frotz
build/
out/
!out/keep.txt
**/deep
a/**/z
abc/**
tmp?
[Tt]emp[0-9]
\\#hash
\\!bang
*.o
!/lib.o
trail \\ 
space.txt   
node_modules
*.[ch]x
ign*/inner
""",
    "sub/.gitignore": "*.tmp\n!x.log\n/only-here.txt\nsub2/\n",
    "sub/deeper/.gitignore": "!debug.log\n*.keep\n",
}
FILES = [
    "a.log", "keep.log", "x.log", "top.txt", "sub/top.txt", "doc/frotz", "doc/sub/frotz", "other/doc/frotz",
    "build/out.o", "sub/build/a.txt", "build.txt", "out/keep.txt", "out/drop.txt", "deep", "x/deep", "x/y/deep",
    "a/z", "a/b/z", "a/b/c/z", "az", "abc/one.txt", "abc/d/two.txt", "abc", "tmp1", "tmpxx", "Temp3", "temp4",
    "temp44", "#hash", "!bang", "lib.o", "src/lib.o", "src/a.o", "trail ", "trailx", "space.txt",
    "node_modules/pkg/index.js", "src/node_modules/m.js", "f.cxx", "f.hxx", "f.cpp",
    "sub/a.tmp", "sub/x.log", "sub/y.log", "sub/only-here.txt", "sub/deeper/only-here.txt", "sub/sub2/q.txt",
    "sub/deeper/debug.log", "sub/deeper/a.keep", "sub/deeper/b.tmp", "sub/deeper/c.log", "sub/keep.log",
    "ignored/inner", "ign/inner/f.txt", "ign/other.txt", "readme.md",
]


def make(root: Path, tree=TREE, files=FILES):
    for rel, text in tree.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    for rel in files:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        if not (root / rel).exists():
            (root / rel).write_text("x")


def all_paths(root: Path):
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git"]
        rel_dir = os.path.relpath(dirpath, root)
        for name in dirs + files:
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            yield rel, (root / rel).is_dir()


def git_ignored(root: Path, paths: list[str]) -> set[str]:
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    done = subprocess.run(["git", "-c", "core.ignorecase=false", "-C", str(root), "check-ignore", "--no-index",
                           "-z", "--stdin"], input="\0".join(paths).encode(), capture_output=True)
    assert done.returncode in (0, 1), done.stderr
    return {p for p in done.stdout.decode().split("\0") if p}


@needs_git
def test_gitignore_rules_give_git_own_answer(tmp_path):
    make(tmp_path)
    paths = [p for p, _ in all_paths(tmp_path)]
    theirs = git_ignored(tmp_path, paths)
    ours = Ignores(file_reader(str(tmp_path)), defaults=[])
    wrong = []
    for rel, is_dir in all_paths(tmp_path):
        # git reports a path inside an ignored folder as ignored too
        ignored = not ours.stores(rel, is_dir).index
        if ignored != (rel in theirs):
            wrong.append((rel, "ours ignored" if ignored else "ours kept"))
    assert not wrong, wrong


@needs_git
def test_a_tree_of_nested_files_agrees_with_git(tmp_path):
    tree = {".gitignore": "*.md\n!docs/*.md\ndocs/private/\n", "docs/.gitignore": "draft*\n!draft-keep.md\n*.md\n",
            "docs/private/.gitignore": "!x.md\n"}
    files = ["a.md", "docs/a.md", "docs/draft-1.md", "docs/draft-keep.md", "docs/b.txt", "docs/private/x.md",
             "docs/private/y.txt", "docs/z/q.md"]
    make(tmp_path, tree, files)
    theirs = git_ignored(tmp_path, [p for p, _ in all_paths(tmp_path)])
    ours = Ignores(file_reader(str(tmp_path)), defaults=[])
    for rel, is_dir in all_paths(tmp_path):
        assert (not ours.stores(rel, is_dir).index) == (rel in theirs), rel


def folder(tmp_path, files: dict, defaults=None) -> Ignores:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    return Ignores(file_reader(str(tmp_path)), defaults=[] if defaults is None else defaults)


def test_gitignore_is_honoured_outside_a_repository(tmp_path):
    ign = folder(tmp_path, {".gitignore": "*.log\n", "a.log": "", "a.md": ""})
    assert not ign.stores("a.log").index and ign.stores("a.md") == Stores()


def test_a_bare_deniceignore_line_is_all(tmp_path):
    ign = folder(tmp_path, {".deniceignore": "secret.md\n"})
    assert ign.stores("secret.md").nothing


@pytest.mark.parametrize("line,expect", [
    ("a.md -index", Stores(False, True, True)),
    ("a.md -vectors", Stores(True, False, True)),
    ("a.md -graph", Stores(True, True, False)),
    ("a.md -all", Stores(False, False, False)),
    ("a.md -vectors -graph", Stores(True, False, False)),
    ("a.md -all +vectors", Stores(False, True, False)),
    ("a.md +all", Stores()),
])
def test_each_switch_reaches_its_store(tmp_path, line, expect):
    assert folder(tmp_path, {".deniceignore": line + "\n"}).stores("a.md") == expect


def test_a_line_with_a_bad_switch_is_skipped_and_said(tmp_path):
    ign = folder(tmp_path, {".deniceignore": "a.md -everything\nb.md -vectors\n"})
    assert ign.stores("a.md") == Stores() and not ign.stores("b.md").vectors
    assert any("not a switch" in p for p in ign.problems)


def test_deniceignore_brings_a_file_back_from_gitignore(tmp_path):
    ign = folder(tmp_path, {".gitignore": "*.log\n", ".deniceignore": "keep.log +all\n"})
    assert ign.stores("keep.log") == Stores() and ign.stores("other.log").nothing


def test_it_can_bring_back_only_some_stores(tmp_path):
    ign = folder(tmp_path, {".gitignore": "*.log\n", ".deniceignore": "a.log +index\n"})
    assert ign.stores("a.log") == Stores(True, False, False)


def test_a_plus_line_brings_a_file_out_of_an_ignored_folder_and_a_bang_does_not(tmp_path):
    ign = folder(tmp_path, {".gitignore": "build/\n!build/a.txt\n", ".deniceignore": "build/b.txt +all\n"})
    assert not ign.stores("build/a.txt").index          # git's rule
    assert ign.stores("build/b.txt") == Stores()
    assert not ign.stores("build/c.txt").index
    assert not ign.prunes("build")                      # the walk must enter it to reach b.txt


def test_the_later_and_deeper_line_wins(tmp_path):
    ign = folder(tmp_path, {".gitignore": "*.md\n", ".deniceignore": "x.md +all\nx.md -vectors\n",
                            "sub/.deniceignore": "*.md +all\n", "sub/deeper/.gitignore": "*.md\n"})
    assert ign.stores("x.md") == Stores(True, False, True)      # within a folder, the later line
    assert ign.stores("y.md").nothing
    assert ign.stores("sub/y.md") == Stores()                    # a subfolder beats its parent
    assert ign.stores("sub/deeper/y.md").nothing                 # and deeper still


def test_gitignore_in_a_folder_is_read_before_its_deniceignore(tmp_path):
    ign = folder(tmp_path, {"sub/.gitignore": "*.md\n", "sub/.deniceignore": "a.md +all\n"})
    assert ign.stores("sub/a.md") == Stores() and ign.stores("sub/b.md").nothing


def test_a_rule_applies_to_its_folder_and_below_only(tmp_path):
    ign = folder(tmp_path, {"sub/.gitignore": "*.md\n/top.md\n"})
    assert ign.stores("a.md") == Stores() and ign.stores("other/a.md") == Stores()
    assert ign.stores("sub/a.md").nothing and ign.stores("sub/x/a.md").nothing
    assert ign.stores("sub/top.md").nothing and ign.stores("sub/x/top.md").nothing    # *.md, not /top.md


def test_an_ignored_folder_is_not_entered(tmp_path):
    ign = folder(tmp_path, {".gitignore": "build/\n"})
    assert ign.prunes("build") and not ign.prunes("src")


def test_the_default_file_holds_what_was_hard_coded():
    ign = Ignores(lambda rel: None)
    for d in (".git", "node_modules", ".venv", "venv", "__pycache__", ".tox", ".mypy_cache",
              ".pytest_cache", ".ruff_cache", ".next", ".cache", ".jarvis-role", ".step-cache"):
        assert ign.prunes(d) and ign.prunes("deep/er/" + d), d
    for name in ("timing.json", "quality.json", "swarm.json", "run.job", "job.log",
                 "research-log.jsonl", "research-used.json"):
        assert ign.stores(f"packages/p/runs/run-1/{name}").nothing, name
    assert ign.stores("packages/p/runs/run-1/research.md") == Stores()
    assert ign.stores("notes/timing.json") == Stores()


def test_the_default_file_can_be_changed_by_a_folders_own_file(tmp_path):
    ign = folder(tmp_path, {".deniceignore": "node_modules/ +all\n"}, defaults=ignore_rules.default_rules())
    assert not ign.prunes("node_modules") and ign.stores("node_modules/a.md") == Stores()


def test_a_regular_expression_character_in_a_pattern_is_only_itself(tmp_path):
    ign = folder(tmp_path, {".gitignore": "a+b.md\n(x).md\n"})
    assert ign.stores("a+b.md").nothing and ign.stores("aab.md") == Stores() and ign.stores("(x).md").nothing

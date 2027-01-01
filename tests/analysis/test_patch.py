import pytest

from kulp.analysis.patch import (
    changed_definitions,
    definition_source,
    editable,
    left_out,
    replace_definition,
    revert_fix,
)
from kulp.services.gitrepo import read_file, revert_on
from tests.fixtures.fakes import git, make_repo, write_files

OLD = '''import os


def helper():
    return 1


class Cart:
    """Holds things."""

    rate = 2

    @property
    def total(self):
        return self.a + self.b

    def clear(self):
        self.a = 0
'''
# The culprit changes a method and a function, and adds one.
NEW = OLD.replace("return self.a + self.b", "return self.a - self.b").replace(
    "def helper():\n    return 1\n", "def helper():\n    return 2\n\n\ndef added():\n    return 3\n"
)


def text(root, path="shop/cart.py", rev="HEAD"):
    return read_file(str(root), rev, path).replace("\r\n", "\n")


@pytest.fixture
def repo(tmp_path):
    root, shas = make_repo(
        tmp_path / "repo",
        [
            {"shop/cart.py": OLD, "tests/test_cart.py": "def test_a():\n    pass\n"},
            {"shop/cart.py": NEW, "tests/test_cart.py": "def test_a():\n    assert True\n"},
            {"README.md": "later\n"},
        ],
    )
    return str(root), shas, root


@pytest.mark.parametrize(
    "path, want",
    [
        ("a.py", True),
        ("src/shop/cart.py", True),
        ("shop/testing.py", True),
        ("tests/helpers.py", False),
        ("test/a.py", False),
        ("shop/test_cart.py", False),
        ("shop/cart_test.py", False),
        ("conftest.py", False),
        (".github/scripts/x.py", False),
        ("../a.py", False),
        ("/etc/a.py", False),
        ("a.txt", False),
        ("", False),
    ],
)
def test_only_source_may_be_edited(path, want):
    assert editable(path) is want


def test_changed_definitions_are_listed_with_their_line_on_head(repo):
    path, shas, _ = repo
    lines = NEW.split("\n")
    assert changed_definitions(path, shas[-1], shas[1]) == [
        ("shop/cart.py", "helper", lines.index("def helper():") + 1),
        ("shop/cart.py", "added", lines.index("def added():") + 1),
        ("shop/cart.py", "Cart.total", lines.index("    def total(self):") + 1),
    ]


def test_a_definition_that_moved_is_cited_where_it_is_now(repo):
    path, shas, root = repo
    write_files(root, {"shop/cart.py": "# one\n# two\n" + NEW})
    git(root, "commit", "-am", "comments")
    found = changed_definitions(path, "HEAD", shas[1])
    assert ("shop/cart.py", "helper", NEW.split("\n").index("def helper():") + 3) in found


def test_what_is_gone_or_unreadable_on_head_is_left_out(repo):
    path, shas, root = repo
    write_files(root, {"shop/cart.py": "def helper(:\n"})
    git(root, "commit", "-am", "broken")
    assert changed_definitions(path, "HEAD", shas[1]) == []


def test_a_change_outside_any_function_names_nothing(tmp_path):
    root, shas = make_repo(tmp_path / "repo", [{"a.py": "X = 1\n"}, {"a.py": "X = 2\n"}])
    assert changed_definitions(str(root), shas[1], shas[1]) == []


def test_definition_source_includes_the_decorators(repo):
    path = repo[0]
    assert definition_source(path, "shop/cart.py", "Cart.total").startswith("    @property\n    def total")
    assert definition_source(path, "shop/cart.py", "Cart.nothing") is None


def test_replace_definition_swaps_one_method_and_keeps_the_rest(repo):
    path = repo[0]
    fix = replace_definition(path, "shop/cart.py", "Cart.total", "def total(self):\n    return self.a + self.b\n")
    assert fix.source == "model"
    want = NEW.replace("return self.a - self.b", "return self.a + self.b")  # the decorator is still there
    assert fix.files["shop/cart.py"].replace("\r\n", "\n") == want
    assert "+        return self.a + self.b" in fix.diff
    assert text(repo[2]) == NEW  # nothing was committed or written


@pytest.mark.parametrize(
    "reply",
    [
        "    @property\n    def total(self):\n        return 0\n",  # already indented, with decorator
        "import math\n\n@property\ndef total(self):\n    return 0\n",  # imports are dropped
    ],
)
def test_replace_definition_accepts_the_ways_a_model_writes_it(repo, reply):
    fix = replace_definition(repo[0], "shop/cart.py", "Cart.total", reply)
    new = fix.files["shop/cart.py"].replace("\r\n", "\n")
    assert new == NEW.replace("return self.a - self.b", "return 0")


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_replace_definition_keeps_the_line_endings(tmp_path, ending):
    root, _ = make_repo(tmp_path / "repo", [{"a.txt": "1\n"}])
    (root / "a.py").write_bytes(f"def f():{ending}    return 1{ending}".encode())
    git(root, "add", "-A")
    git(root, "commit", "-m", "a")
    fix = replace_definition(str(root), "a.py", "f", "def f():\n    return 2")
    assert fix.files["a.py"] == f"def f():{ending}    return 2{ending}"


@pytest.mark.parametrize(
    "path, name, source",
    [
        ("shop/cart.py", "missing", "def missing(): ..."),
        ("shop/cart.py", "helper", "def other(): ..."),
        ("shop/cart.py", "helper", "def helper(:"),
        ("shop/cart.py", "helper", "x = 1\ndef helper(): ..."),
        ("shop/cart.py", "helper", "def helper():\n    return 2\n"),  # nothing changes
        ("shop/cart.py", "helper", "def helper():\n    # a comment\n    return 2\n"),
        ("shop/cart.py", "helper", ""),
        ("../cart.py", "helper", "def helper(): ..."),
        ("tests/test_cart.py", "test_a", "def test_a(): ..."),
        (".github/scripts/x.py", "f", "def f(): ..."),
        ("shop/none.py", "f", "def f(): ..."),
    ],
)
def test_replace_definition_rejects(repo, path, name, source):
    with pytest.raises(ValueError):
        replace_definition(repo[0], path, name, source)


def test_a_name_defined_twice_cannot_be_replaced(tmp_path):
    two = "class A:\n    @property\n    def x(self):\n        return 1\n\n    @x.setter\n    def x(self, v):\n        pass\n"
    root, _ = make_repo(tmp_path / "repo", [{"a.py": two}])
    with pytest.raises(ValueError, match="single definition"):
        replace_definition(str(root), "a.py", "A.x", "def x(self):\n    return 2\n")


def test_overloads_do_not_hide_the_real_function(tmp_path):
    source = "from typing import overload\n\n\n@overload\ndef f(a: int): ...\n\n\ndef f(a):\n    return 1\n"
    root, _ = make_repo(tmp_path / "repo", [{"a.py": source}])
    fix = replace_definition(str(root), "a.py", "f", "def f(a):\n    return 2\n")
    assert fix.files["a.py"].replace("\r\n", "\n") == source.replace("return 1", "return 2")


def test_revert_fix_restores_the_source_and_leaves_the_culprits_tests_alone(repo):
    path, shas, _ = repo
    fix = revert_fix(path, shas[-1], revert_on(path, shas[-1], shas[1]))
    assert fix.source == "revert" and list(fix.files) == ["shop/cart.py"]
    assert fix.files["shop/cart.py"].replace("\r\n", "\n") == OLD
    assert "test_cart" not in fix.diff


def test_revert_fix_never_deletes_a_file(tmp_path):
    root, shas = make_repo(tmp_path / "repo", [{"a.py": "X = 1\n"}, {"a.py": "X = 2\n", "new.py": "Y = 1\n"}])
    fix = revert_fix(str(root), shas[1], revert_on(str(root), shas[1], shas[1]))
    assert list(fix.files) == ["a.py"] and "new.py" not in fix.diff


def test_left_out_names_what_the_undo_changes_and_the_fix_does_not_carry(tmp_path):
    before = {"a.py": "X = 1\n", "data.cfg": "1\n", "notes.md": "1\n", "tests/test_a.py": "1\n"}
    after = {"a.py": "X = 2\n", "data.cfg": "2\n", "notes.md": "2\n", "tests/test_a.py": "2\n", "new.py": "Y = 1\n"}
    root, shas = make_repo(tmp_path / "repo", [before, after])
    undone = revert_on(str(root), shas[1], shas[1])
    fix = revert_fix(str(root), shas[1], undone)
    assert left_out(str(root), shas[1], undone, fix) == ["data.cfg", "new.py"]


def test_left_out_is_empty_when_the_fix_carries_the_whole_source_change(tmp_path):
    root, shas = make_repo(tmp_path / "repo", [{"a.py": "X = 1\n"}, {"a.py": "X = 2\n"}])
    undone = revert_on(str(root), shas[1], shas[1])
    assert left_out(str(root), shas[1], undone, revert_fix(str(root), shas[1], undone)) == []


def test_revert_fix_is_none_when_no_source_would_change(tmp_path):
    root, shas = make_repo(tmp_path / "repo", [{"pyproject.toml": "a\n"}, {"pyproject.toml": "b\n"}])
    assert revert_fix(str(root), shas[1], revert_on(str(root), shas[1], shas[1])) is None

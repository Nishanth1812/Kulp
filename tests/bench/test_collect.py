"""Finding candidate fixes, and confirming them into benchmark cases."""

import json
from contextlib import contextmanager

import pytest

from bench.collect import SAYS_IT_WORKED, build, find, linked_issue, only_tests, tuning_issues, touched_tests
from bench.dataset import Entry
from tests.fixtures.fakes import git, make_repo

BEFORE = """import pytest

def test_old():
    assert 1

def test_grows():
    assert 1

class TestBox:
    def test_lid(self):
        assert 1
"""
AFTER = """import pytest

LIMIT = 3

@pytest.fixture
def box():
    return []

def helper():
    return LIMIT

def test_old():
    assert 1

def test_grows():
    assert helper()

def test_new(box):
    assert box == []

class TestBox:
    def test_lid(self):
        assert 1

    def test_hinge(self):
        assert 2

class TestOther:
    def test_far(self):
        assert 1
"""


def test_touched_tests_are_the_new_and_changed_ones():
    assert touched_tests(BEFORE, AFTER) == ["test_grows", "test_new", "TestBox::test_hinge", "TestOther::test_far"]


def test_a_new_test_file_is_all_new_and_a_broken_one_has_none():
    assert touched_tests(None, "def test_a():\n    pass\n") == ["test_a"]
    assert touched_tests(BEFORE, BEFORE) == []
    assert touched_tests(None, "def test_a(:\n") == []


def test_only_the_touched_tests_are_kept_with_what_they_need():
    code = only_tests(AFTER, ["test_new", "TestBox::test_hinge"])
    for kept in ("import pytest", "LIMIT = 3", "def box", "def helper", "def test_new", "def test_hinge"):
        assert kept in code
    for gone in ("test_old", "test_grows", "test_lid", "test_far"):
        assert gone not in code
    compile(code, "test_kulp_bench.py", "exec")


def test_imports_that_only_the_removed_tests_needed_are_dropped():
    code = """from __future__ import annotations
import os
import a.b
from pkg import NEW, used, by_fixture_name
from other import *
from x import y as z

def test_old():
    NEW, os, z

def test_new(by_fixture_name):
    used(a.b)
"""
    kept = only_tests(code, ["test_new"]).splitlines()
    assert [line for line in kept if line.startswith(("from ", "import "))] == [
        "from __future__ import annotations",
        "import a.b",
        "from pkg import used, by_fixture_name",
        "from other import *",
    ]


UNITTEST = """from unittest import TestCase

class AdjacentTests(TestCase):
    def test_typical(self):
        self.assertTrue(1)

    def test_empty(self):
        self.assertTrue(1)

class Shared:
    def test_only(self):
        pass
"""


def test_unittest_classes_are_read_whatever_they_are_called():
    changed = UNITTEST.replace("def test_empty(self):\n        self.assertTrue(1)", "def test_empty(self):\n        self.assertTrue(2)")
    assert touched_tests(UNITTEST, changed) == ["AdjacentTests::test_empty"]
    code = only_tests(changed, ["AdjacentTests::test_empty"])
    # A class is never removed: something else may be built on it.
    assert "def test_empty" in code and "def test_typical" not in code and "class Shared:\n    pass" in code
    compile(code, "test_kulp_bench.py", "exec")


@pytest.mark.parametrize(
    "body, number",
    [
        ("Fixes #12", 12),
        ("closes: https://github.com/o/r/issues/13.", 13),
        ("Resolved o/r#14", 14),
        ("related to #15", None),
        ("fixes other/thing#16", None),
        ("fixes https://github.com/other/thing/issues/16", None),
        (None, None),
    ],
)
def test_linked_issue(body, number):
    assert linked_issue(body, "o/r") == number


def test_tuning_issues_are_read_from_the_evals(tmp_path):
    (tmp_path / "phase2.json").write_text('[{"issue": "https://github.com/o/r/issues/5"}]', encoding="utf-8")
    assert tuning_issues(tmp_path) == {"https://github.com/o/r/issues/5"}


class Github:
    """The few API replies `find` asks for."""

    def __init__(self, pulls: dict[int, dict]):
        self.pulls, self.asked = pulls, []

    def __call__(self, path, token):
        self.asked.append(path)
        if path.startswith("/search/issues"):
            numbers = list(self.pulls) if path.endswith("page=1") else []
            items = [{"number": n, "body": self.pulls[n]["body"], "created_at": "2024-03-01T00:00:00Z"} for n in numbers]
            return {"items": items}
        parts = path.split("/")
        if parts[4] == "issues":
            number = int(parts[5])
            if path.split("?", 1)[0].endswith("/comments"):
                return [
                    {"body": "me too", "updated_at": "2024-01-01T00:00:00Z"},
                    {"body": "a regression, fixed by now", "updated_at": "2024-09-01T00:00:00Z"},
                ]
            extra = {"pull_request": {}} if number == 666 else {}
            text = self.pulls_for(number).get("issue", "This used to work.")
            return {"title": f"bug {number}", "body": text, **extra}
        pull = self.pulls[int(parts[5])]
        if parts[-1] == "files":
            return [{"filename": name} for name in pull.get("files", ["src/a.py", "tests/test_a.py"])]
        return {"merge_commit_sha": "a" * 40}

    def pulls_for(self, issue: int) -> dict:
        return next(pull for pull in self.pulls.values() if (pull["body"] or "").endswith(f"#{issue}"))


def test_find_keeps_fixes_of_regressions_that_touch_a_test():
    github = Github(
        {
            1: {"body": "Fixes #10"},
            2: {"body": "a tidy up"},
            3: {"body": "Fixes #30", "files": ["src/a.py"]},
            4: {"body": "Fixes #40", "files": ["tests/test_a.py"]},
            5: {"body": "Fixes #50"},  # used for tuning
            6: {"body": "Fixes #666"},  # that is a pull request
            7: {"body": "Fixes #70", "issue": "It would be nice to have this. A regression test is easy."},
        }
    )
    found = find("o/r", "tok", get=github, skip={"https://github.com/o/r/issues/50"})
    assert found == [
        {
            "id": "o-r-10",
            "issue_url": "https://github.com/o/r/issues/10",
            "fix_sha": "a" * 40,
            "fix_pr": 1,
            "as_of": "2024-03-01T00:00:00Z",
            "test_files": ["tests/test_a.py"],
            "issue_text": "bug 10\n\nThis used to work.\n\nme too",  # the later comment is hidden
        }
    ]
    # One page was not full, so no more were asked for.
    assert sum(path.startswith("/search") for path in github.asked) == 1


@pytest.mark.parametrize(
    "text, is_one",
    [
        ("This used to work", True),
        ("Regression in 8.1", True),
        ("broken since 2.0", True),
        ("after upgrading to 8.4 it fails", True),
        ("it no longer strips codes", True),
        ("this worked in version 3", True),
        ("adds regression tests", False),
        ("with regression coverage", False),
        ("please add support for dates", False),
    ],
)
def test_only_issues_saying_it_used_to_work_are_regressions(text, is_one):
    assert bool(SAYS_IT_WORKED.search(text)) is is_one


@pytest.mark.parametrize("status, stops", [("404: Not Found", False), ("403: rate limit exceeded", True)])
def test_only_a_missing_issue_is_passed_over(status, stops):
    github = Github({1: {"body": "Fixes #10"}})

    def get(path, token):
        if "/issues/10" in path:
            raise RuntimeError(f"GitHub request {path} failed: HTTP Error {status}")
        return github(path, token)

    if stops:  # carrying on would lose candidates without saying so
        with pytest.raises(RuntimeError):
            find("o/r", "tok", get=get)
    else:
        assert find("o/r", "tok", get=get) == []


@pytest.fixture
def fixed(tmp_path):
    """ok (released), broken, fixed with a new test."""
    repo, shas = make_repo(tmp_path / "repo", [{"state.txt": "ok\n", "tests/test_a.py": "def test_old():\n    pass\n"}])
    git(repo, "tag", "v1.0")
    for state, test in (("broken", "def test_old():\n    pass\n"), ("ok", "def test_old():\n    pass\n\ndef test_new():\n    pass\n")):
        (repo / "state.txt").write_text(f"{state}\n", encoding="utf-8")
        (repo / "tests" / "test_a.py").write_text(test, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "--allow-empty", "-m", state)
        shas.append(git(repo, "rev-parse", "HEAD"))
    return repo, shas


class Case:
    def __init__(self, fixed, outage=False):
        self.repo, self.shas = fixed
        self.outage, self.cloned, self.tests = outage, [], []

    @contextmanager
    def clone(self, url):
        self.cloned.append(url)
        yield str(self.repo)

    def factory(self, case):
        self.tests.append(case["test"])

        def evaluate(sha, cap_date=None):
            if self.outage:
                raise RuntimeError("Docker is not running")
            if "test_never" in case["test"]["code"] and sha != self.shas[2]:
                return "bad"  # it asks for something that did not exist before the fix
            return "bad" if git(self.repo, "show", f"{sha}:state.txt") == "broken" else "good"

        return evaluate


def candidate(fixed, **fields):
    _, shas = fixed
    known = {
        "id": "o-r-10",
        "issue_url": "https://github.com/o/r/issues/10",
        "fix_sha": shas[2],
        "fix_pr": 1,
        "as_of": "2024-03-01T00:00:00Z",
        "test_files": ["tests/test_a.py"],
        "issue_text": "it breaks",
    }
    return {**known, **fields}


def lines(path):
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()] if path.exists() else []


def run(tmp_path, case, *candidates):
    found = tmp_path / "candidates.jsonl"
    found.write_text("".join(json.dumps(one) + "\n" for one in candidates), encoding="utf-8")
    out = tmp_path / "kulpbench.jsonl"
    build(found, out, case.clone, case.factory)
    return out, out.with_suffix(".rejected.jsonl")


def test_build_writes_a_confirmed_case_with_only_the_new_test(tmp_path, fixed):
    case = Case(fixed)
    out, rejected = run(tmp_path, case, candidate(fixed))
    [entry] = [Entry(**line) for line in lines(out)]
    assert entry.head_sha == fixed[1][1] and entry.culprit_sha == fixed[1][1]
    assert entry.test.path == "tests/test_kulp_bench.py"
    assert "test_new" in entry.test.code and "test_old" not in entry.test.code
    assert case.cloned == ["https://github.com/o/r"] and not rejected.exists()


@pytest.mark.parametrize(
    "fields, why",
    [
        ({"test_files": ["tests/test_missing.py"]}, "no test was added or changed"),
        ({"fix_sha": "0" * 40}, "the fix's commit could not be read"),
        ({"issue_text": "broke in #1"}, "the issue already names"),
    ],
)
def test_build_records_why_a_candidate_is_refused(tmp_path, fixed, fields, why):
    out, rejected = run(tmp_path, Case(fixed), candidate(fixed, **fields))
    assert lines(out) == []
    [row] = lines(rejected)
    assert row["id"] == "o-r-10" and why in row["reason"] and "issue_text" not in row


def test_each_new_test_is_tried_alone(tmp_path, fixed):
    repo, shas = fixed
    (repo / "tests" / "test_a.py").write_text(
        "def test_old():\n    pass\n\ndef test_never():\n    pass\n\ndef test_new():\n    pass\n", encoding="utf-8"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "--amend", "--no-edit")
    shas[2] = git(repo, "rev-parse", "HEAD")
    out, rejected = run(tmp_path, Case(fixed), candidate(fixed))
    [entry] = [Entry(**line) for line in lines(out)]
    assert "def test_new" in entry.test.code and "test_never" not in entry.test.code and not rejected.exists()


class UndoFails(Case):
    """Undoing the suspect does not make `test_stuck` pass."""

    def factory(self, case):
        evaluate = super().factory(case)

        def check(sha, cap_date=None):
            if cap_date and "test_stuck" in case["test"]["code"]:
                return "bad"
            return evaluate(sha, cap_date)

        return check


@pytest.mark.parametrize(
    "tests, kept, confirmed",
    [
        (("test_stuck", "test_new"), "test_new", True),  # a confirmed one beats an earlier suspect
        (("test_stuck", "test_never"), "test_stuck", False),
    ],
)
def test_a_confirmed_test_is_preferred_to_an_unconfirmed_one(tmp_path, fixed, tests, kept, confirmed):
    repo, shas = fixed
    added = "".join(f"\ndef {name}():\n    pass\n" for name in tests)
    (repo / "tests" / "test_a.py").write_text(f"def test_old():\n    pass\n{added}", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "--amend", "--no-edit")
    shas[2] = git(repo, "rev-parse", "HEAD")
    out, rejected = run(tmp_path, UndoFails(fixed), candidate(fixed))
    [entry] = [Entry(**line) for line in lines(out)]
    assert f"def {kept}(" in entry.test.code and entry.confirmed is confirmed and not rejected.exists()


def test_build_skips_what_it_has_already_settled(tmp_path, fixed):
    run(tmp_path, Case(fixed), candidate(fixed))
    again = Case(fixed)
    out, _ = run(tmp_path, again, candidate(fixed))
    assert again.cloned == [] and len(lines(out)) == 1


def test_an_outage_is_not_recorded_so_the_case_is_tried_again(tmp_path, fixed):
    out, rejected = run(tmp_path, Case(fixed, outage=True), candidate(fixed))
    assert lines(out) == [] and lines(rejected) == []

"""Kulp's tests for SWT-bench, in the form its harness reads."""

import subprocess

from bench.swt import PYTEST_REPOS, predictions
from kulp.models import ReproTest
from tests.fixtures.fakes import git, make_repo

TEST = ReproTest(path="tests/test_kulp_1.py", code="def test_it():\n    assert 1\n")


def rows(*repos):
    return [{"instance_id": f"{repo.replace('/', '__')}-{number}", "repo": repo} for number, repo in enumerate(repos)]


def test_swt_excludes_non_pytest_repos():
    assert "django/django" not in PYTEST_REPOS and "sympy/sympy" not in PYTEST_REPOS
    asked = []
    found = predictions(rows("django/django", "psf/requests"), lambda row: asked.append(row["repo"]), "m")
    assert asked == ["psf/requests"] and len(found) == 1


def test_prediction_patch_adds_one_test_file(tmp_path):
    [found] = predictions(rows("psf/requests"), lambda row: TEST, "openrouter:some/model:free")
    assert found["instance_id"] == "psf__requests-0"
    assert found["model_name_or_path"] == "openrouter:some/model:free"
    repo, _ = make_repo(tmp_path / "repo", [{"a": "x\n"}])
    patch = found["model_patch"].encode()
    subprocess.run(["git", "-C", str(repo), "apply", "-"], input=patch, check=True)
    assert (repo / TEST.path).read_text("utf-8") == TEST.code
    assert git(repo, "status", "--porcelain", "-uall") == f"?? {TEST.path}"


def test_no_test_is_an_empty_patch():
    assert predictions(rows("psf/requests"), lambda row: None, "m")[0]["model_patch"] == ""


def test_an_outage_leaves_the_instance_for_later():
    def outage(row):
        raise RuntimeError("rate limit")

    assert predictions(rows("psf/requests"), outage, "m") == []

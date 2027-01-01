"""What Kulp is compared against: plain git bisect, a model ranking diffs, and a model alone."""

import pytest

from bench.baselines import bare, llm_rank, plain_bisect
from bench.dataset import Entry
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import ReproTest
from tests.fixtures.fakes import FakeLLM, RepoSandbox, bug_report, git, make_repo

FIX_TEST = ReproTest(path="tests/test_kulp_bench.py", code="def test_from_the_fix():\n    assert True\n")
KULPS = ReproTest(path="tests/test_kulp_1.py", code="def test_kulps():\n    assert True\n")


@pytest.fixture
def history(tmp_path):
    """ok (good), ok, broken, unrelated."""
    repo, shas = make_repo(tmp_path / "repo", [{"state.txt": "ok\n", "tests/test_a.py": ""}])
    for number, (state, subject) in enumerate([("ok", "tidy"), ("broken", "Parse faster"), ("broken", "docs")]):
        (repo / "state.txt").write_text(f"{state}\n", encoding="utf-8")
        (repo / f"n{number}").write_text("x", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", subject)
        shas.append(git(repo, "rev-parse", "HEAD"))
    return repo, shas


def entry(shas) -> Entry:
    return Entry(
        id="o-r-1", issue_url="https://github.com/o/r/issues/1", head_sha=shas[-1], culprit_sha=shas[2],
        fix_sha=shas[-1], test=FIX_TEST, as_of="2024-03-01T00:00:00Z", confirmed=True,
    )  # fmt: skip


def deps(sandbox, llm=None, **settings) -> Deps:
    known = Settings(provider="groq", model="m", llm_api_key="k", **settings)
    return Deps(llm, sandbox, known, fetch_issue=None)


def test_plain_bisect_names_the_commit_without_passing_a_cap_date(history):
    repo, shas = history
    sandbox = RepoSandbox(repo)
    assert plain_bisect(entry(shas), KULPS, shas[0], deps(sandbox)) == shas[2]
    assert sandbox.cap_dates and set(sandbox.cap_dates) == {None}


def test_plain_bisect_uses_kulps_test_not_the_fix_test(history):
    repo, shas = history
    sandbox = RepoSandbox(repo)
    plain_bisect(entry(shas), KULPS, shas[0], deps(sandbox))
    assert set(sandbox.codes) == {KULPS.code}
    assert set(sandbox.removed) == set(sandbox.commits) - {repo.name}  # no checkout is left behind


@pytest.mark.parametrize("installs", [lambda sha, dated: False, lambda sha, dated: True])
def test_plain_bisect_answers_none_when_the_test_does_not_fail_on_head(history, installs):
    repo, shas = history
    (repo / "state.txt").write_text("ok\n", encoding="utf-8")
    git(repo, "commit", "-am", "fixed")
    head = git(repo, "rev-parse", "HEAD")
    assert plain_bisect(entry([*shas, head]), KULPS, shas[0], deps(RepoSandbox(repo, installs=installs))) is None


def test_llm_rank_names_the_commit_the_model_picks(history):
    repo, shas = history
    llm = FakeLLM([f"COMMIT: {shas[2][:12]}"])
    assert llm_rank(entry(shas), bug_report(), shas[0], deps(RepoSandbox(repo), llm)) == shas[2]
    assert llm.calls == 1 and "Parse faster" in llm.prompts[0] and "+broken" in llm.prompts[0]
    assert shas[0][:12] not in llm.prompts[0]  # the good commit is not a suspect


@pytest.mark.parametrize("reply", ["NOT SURE", "I think it was deadbeef12", "no idea"])
def test_llm_rank_rejects_sha_outside_range_and_may_not_know(history, reply):
    repo, shas = history
    llm = FakeLLM([reply, reply])
    assert llm_rank(entry(shas), bug_report(), shas[0], deps(RepoSandbox(repo), llm)) is None


def test_llm_rank_batches_large_ranges(tmp_path):
    states = [{"state.txt": "ok\n", "a.txt": f"{number}\n"} for number in range(60)]
    repo, shas = make_repo(tmp_path / "repo", states)
    wanted = shas[41]

    class Picks(FakeLLM):
        def complete(self, system, user, name, temperature=0.0):
            self.prompts.append(user)
            listed = [word for word in user.split() if any(sha.startswith(word) for sha in shas[1:]) and len(word) >= 7]
            best = [word for word in listed if wanted.startswith(word)]
            return "\n".join(best or listed[:1]) if listed else "NOT SURE"

    llm = Picks([])
    found = llm_rank(entry(shas), bug_report(), shas[0], deps(RepoSandbox(repo), llm, context_chars=2000))
    assert found == wanted and len(llm.prompts) > 2
    assert max(len(prompt) for prompt in llm.prompts) <= 2000


def test_bare_makes_exactly_one_model_call(history):
    repo, shas = history
    llm = FakeLLM(["```python\ndef test_x():\n    assert False\n```"])
    report = bug_report(title="Parsing breaks", body="parse('a') raises")
    test = bare(entry(shas), report, deps(RepoSandbox(repo), llm))
    assert test.path == "tests/test_kulp_1.py" and "def test_x" in test.code
    assert llm.calls == 1 and "parse('a') raises" in llm.prompts[0]
    assert FIX_TEST.code not in llm.prompts[0]


def test_bare_gives_up_without_asking_again(history):
    repo, shas = history
    llm = FakeLLM(["I cannot write that."])
    assert bare(entry(shas), bug_report(), deps(RepoSandbox(repo), llm)) is None
    assert llm.calls == 1

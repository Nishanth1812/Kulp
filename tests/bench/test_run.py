"""Running every system over the cases, once each, and scoring what they produce."""

from types import SimpleNamespace

import pytest

from bench.dataset import Entry
from bench.run import Result, cached_fetch, cost_of, fail_to_pass, read_results, ready, run_all, runner
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import ReproTest
from kulp.sandbox.client import SandboxError
from tests.fixtures.fakes import FakeLLM, RepoSandbox, git, make_repo

FREE = "openrouter:some/model:free"
PAID = "openrouter:some/model"
TEST = ReproTest(path="tests/test_kulp_1.py", code="def test_it():\n    assert True\n")
MESSAGE = "ValueError: invalid date string"
ISSUE = {"title": "parse fails", "body": f"```python\nfrom pkg import parse\nparse('x')\n```\n{MESSAGE}", "comments": []}
SUMMARY = "SUMMARY: parse fails\nEXPECTED: a date\nACTUAL: an error\nWORKED_IN: NONE"
REPLY = "```python\nfrom pkg import parse\ndef test_a():\n    assert parse('x') == 2\n```"


@pytest.fixture
def history(tmp_path, monkeypatch):
    """ok (v1.0), ok, broken, unrelated, fixed; a year apart."""
    states = ["ok", "ok", "broken", "broken", "ok"]
    repo, shas = tmp_path / "repo", []
    for number, state in enumerate(states):
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"{2020 + number}-01-01T00:00:00+00:00")
        files = {"pkg/__init__.py": "def parse(text):\n    return 1\n", "state.txt": f"{state}\n", f"n{number}": "x"}
        if not shas:
            _, shas = make_repo(repo, [files])
            continue
        for name, text in files.items():
            (repo / name).write_text(text, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-m", f"change {number}")
        shas.append(git(repo, "rev-parse", "HEAD"))
    git(repo, "tag", "v1.0", shas[0])
    return repo, shas


def entry(shas=None, **fields) -> Entry:
    known = {
        "id": "o-r-1", "issue_url": "https://github.com/o/r/issues/1",
        "head_sha": shas[3] if shas else "1" * 40, "culprit_sha": shas[2] if shas else "2" * 40,
        "fix_sha": shas[4] if shas else "3" * 40, "test": TEST, "as_of": "2024-03-01T00:00:00Z", "confirmed": True,
    }  # fmt: skip
    return Entry(**{**known, **fields})


def row(number="o-r-1", **fields) -> Result:
    known = {"id": number, "system": "kulp", "model": FREE, "run_id": "x", "reproduced": True, "cost_usd": 0.0}
    return Result(**{**known, **fields})


def one_by_one(seen, **fields):
    def run_one(case):
        seen.append(case.id)
        return row(case.id, **fields)

    return run_one


CASES = [entry(id=f"o-r-{number}") for number in range(1, 6)]


def test_resume_skips_finished_ids(tmp_path):
    out, seen = tmp_path / "results.jsonl", []
    run_all(CASES[:2], "kulp", FREE, out, 0, one_by_one(seen))
    run_all(CASES[:3], "kulp", FREE, out, 0, one_by_one(seen))
    assert seen == ["o-r-1", "o-r-2", "o-r-3"]
    assert [one.id for one in read_results(out)] == seen


def test_another_model_or_system_is_not_finished_by_this_one(tmp_path):
    out, seen = tmp_path / "results.jsonl", []
    run_all(CASES[:1], "kulp", FREE, out, 0, one_by_one(seen))
    run_all(CASES[:1], "bare", FREE, out, 0, one_by_one(seen, system="bare"))
    run_all(CASES[:1], "kulp", "groq:other", out, 0, one_by_one(seen, model="groq:other"))
    assert len(seen) == 3


def test_infra_error_is_retried_next_time(tmp_path):
    out = tmp_path / "results.jsonl"

    def outage(case):
        raise RuntimeError("429 rate limit")

    run_all(CASES[:1], "kulp", FREE, out, 0, outage)
    [first] = read_results(out)
    assert first.infra_error and "429" in first.reason and not first.reproduced
    seen = []
    run_all(CASES[:1], "kulp", FREE, out, 0, one_by_one(seen))
    assert seen == ["o-r-1"] and [one.infra_error for one in read_results(out)] == [False]  # the latest counts


def test_three_outages_in_a_row_stop_the_run(tmp_path):
    seen = []

    def outage(case):
        seen.append(case.id)
        raise RuntimeError("daily quota")

    run_all(CASES, "kulp", FREE, tmp_path / "r.jsonl", 0, outage)
    assert len(seen) == 3


def test_stops_at_cost_cap(tmp_path):
    seen = []
    run_all(CASES, "kulp", PAID, tmp_path / "r.jsonl", 0.5, one_by_one(seen, model=PAID, cost_usd=0.3))
    assert seen == ["o-r-1", "o-r-2"]


def test_a_paid_run_stops_when_its_cost_is_unknown(tmp_path):
    seen = []
    run_all(CASES, "kulp", PAID, tmp_path / "r.jsonl", 5, one_by_one(seen, model=PAID, cost_usd=None))
    assert seen == ["o-r-1"]


def deps(sandbox, llm=None, fetch=lambda *args, **kwargs: ISSUE) -> Deps:
    return Deps(llm, sandbox, Settings(provider="groq", model="m", llm_api_key="k"), fetch_issue=fetch)


@pytest.mark.parametrize("head, fix, counted", [(3, 4, True), (3, 3, False), (1, 4, False)])
def test_claimed_reproduction_that_still_fails_after_the_fix_is_not_counted(history, head, fix, counted):
    repo, shas = history
    case = entry(shas, head_sha=shas[head], fix_sha=shas[fix])
    sandbox = RepoSandbox(repo)
    assert fail_to_pass(case, TEST, deps(sandbox)) is counted
    assert set(sandbox.removed) == set(sandbox.commits) - {repo.name}


def test_a_commit_that_does_not_install_scores_nothing(history):
    repo, shas = history
    assert fail_to_pass(entry(shas), TEST, deps(RepoSandbox(repo, installs=lambda sha, dated: False))) is False


def kulp_run(history, tmp_path, sandbox=None, alive=lambda: True, llm=None):
    repo, shas = history
    sandbox = sandbox or RepoSandbox(repo, fail="ValueError", message=MESSAGE)
    llm = llm or FakeLLM([SUMMARY] + [REPLY] * 8)
    run_one = runner("kulp", FREE, deps(sandbox, llm), tmp_path / "r.jsonl", alive=alive)
    return run_one(entry(shas)), sandbox


def test_kulp_run_records_test_culprit_score_and_commits(history, tmp_path):
    repo, shas = history
    plain_fails = RepoSandbox(repo, fail="ValueError", message=MESSAGE, installs=lambda sha, dated: dated or sha != shas[0])
    result, sandbox = kulp_run(history, tmp_path, plain_fails)
    assert (result.reproduced, result.fail_to_pass) == (True, True), result.reason
    assert result.culprit_sha == shas[2] and result.good_sha == shas[0]
    assert "def test_" in result.test.code and result.cost_usd == 0.0 and not result.infra_error
    assert sorted(result.commits) == sorted([(shas[0], False, True), (shas[2], True, True),
                                             (shas[1], True, True), (shas[3], True, True)])  # fmt: skip
    assert set(sandbox.removed) == set(sandbox.commits) - {repo.name}


def test_the_issue_is_read_as_it_stood_when_the_fix_was_opened(history, tmp_path):
    repo, shas = history
    asked = []

    def fetch(*args, **kwargs):
        asked.append(kwargs.get("as_of"))
        return ISSUE

    given = deps(RepoSandbox(repo, fail="ValueError", message=MESSAGE), FakeLLM([SUMMARY] + [REPLY] * 8), fetch)
    runner("kulp", FREE, given, tmp_path / "r.jsonl", alive=lambda: True)(entry(shas))
    assert asked == ["2024-03-01T00:00:00Z"]


def test_a_search_that_broke_down_is_not_a_verdict(history, tmp_path):
    repo, _ = history

    class Dies(RepoSandbox):
        def checkout(self, repo_url, commit):
            if len(self.commits) > 1:
                raise SandboxError("Docker is not running")
            return super().checkout(repo_url, commit)

    with pytest.raises(RuntimeError, match="Docker is not running"):
        kulp_run(history, tmp_path, Dies(repo, fail="ValueError", message=MESSAGE))


def test_a_failure_with_docker_gone_is_not_a_verdict(history, tmp_path):
    repo, _ = history
    with pytest.raises(RuntimeError, match="Docker"):
        kulp_run(history, tmp_path, RepoSandbox(repo, installs=lambda sha, dated: False), alive=lambda: False)


def kulp_row(out, shas, **fields):
    known = {"test": TEST, "good_sha": shas[0]}
    out.write_text(row(**{**known, **fields}).model_dump_json() + "\n", encoding="utf-8")


def test_plain_bisect_starts_from_kulps_test_and_good_point(history, tmp_path):
    repo, shas = history
    out = tmp_path / "r.jsonl"
    kulp_row(out, shas)
    result = runner("plain_bisect", FREE, deps(RepoSandbox(repo)), out, alive=lambda: True)(entry(shas))
    assert result.culprit_sha == shas[2] and result.system == "plain_bisect" and not result.reproduced


@pytest.mark.parametrize(
    "fields, why", [({"good_sha": ""}, "no good point"), ({"test": None, "reproduced": False}, "no test")]
)
def test_plain_bisect_records_why_it_has_nothing_to_search(history, tmp_path, fields, why):
    repo, shas = history
    out = tmp_path / "r.jsonl"
    kulp_row(out, shas, **fields)
    result = runner("plain_bisect", FREE, deps(RepoSandbox(repo)), out, alive=lambda: True)(entry(shas))
    assert result.culprit_sha is None and why in result.reason


def test_llm_rank_reads_the_issue_without_asking_the_model_to(history, tmp_path):
    repo, shas = history
    out = tmp_path / "r.jsonl"
    kulp_row(out, shas)
    llm = FakeLLM([shas[2][:12]])
    result = runner("llm_rank", FREE, deps(RepoSandbox(repo), llm), out, alive=lambda: True)(entry(shas))
    assert result.culprit_sha == shas[2] and llm.calls == 1


def test_bare_is_scored_like_kulp(history, tmp_path):
    repo, shas = history
    given = deps(RepoSandbox(repo), FakeLLM([REPLY]))
    result = runner("bare", FREE, given, tmp_path / "r.jsonl", alive=lambda: True)(entry(shas))
    assert result.reproduced and result.fail_to_pass and result.culprit_sha is None


def test_baselines_wait_for_kulps_answer(tmp_path):
    rows = [row("o-r-1"), row("o-r-2", infra_error=True, reproduced=False)]
    assert [one.id for one in ready(CASES[:3], "llm_rank", FREE, rows)] == ["o-r-1"]
    assert ready(CASES[:3], "bare", FREE, rows) == CASES[:3]


def observations(*pages):
    pages = list(pages) * 2  # asked twice, to see that the answer has stopped growing

    def get_many(**kwargs):
        costs, cursor = pages.pop(0)
        return SimpleNamespace(data=[SimpleNamespace(total_cost=one) for one in costs], meta=SimpleNamespace(cursor=cursor))

    return SimpleNamespace(api=SimpleNamespace(observations=SimpleNamespace(get_many=get_many)), flush=lambda: None)


def test_a_free_model_costs_nothing():
    assert cost_of("id", FREE, client=None) == 0.0


def test_a_paid_models_cost_is_the_sum_of_its_calls():
    client = observations(([0.25, None], "next"), ([0.5], None))
    assert cost_of("id", PAID, client=client, wait=lambda seconds: None) == 0.75


def test_a_cost_langfuse_does_not_have_is_unknown():
    client = observations(*[([], None)] * 20)
    assert cost_of("id", PAID, client=client, wait=lambda seconds: None) is None


def test_an_issue_is_fetched_once(tmp_path):
    asked = []

    def fetch(owner, repo, number, token=None, as_of=None):
        asked.append(number)
        return ISSUE

    path = tmp_path / "issues.json"
    assert cached_fetch(path, fetch)("o", "r", 1, None, as_of="d") == ISSUE
    assert cached_fetch(path, fetch)("o", "r", 1, None, as_of="d") == ISSUE
    cached_fetch(path, fetch)("o", "r", 1, None, as_of="later")
    assert asked == [1, 1]

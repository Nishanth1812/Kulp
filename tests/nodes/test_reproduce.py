import pytest

from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import RunResult, RunState
from kulp.nodes.reproduce import reproduce
from kulp.services.llm import LLMError
from tests.fixtures.fakes import FakeLLM, FakeSandbox, bug_report, write_files

MATCH = RunResult(outcome="failed", exception_type="ValueError", message="ValueError: invalid date string")
ODD = RunResult(outcome="failed", exception_type="AssertionError", message="assert 1 == 2")
PASSED = RunResult(outcome="passed")


def test_code(n):
    return f"```python\nfrom pkg import parse\ndef test_{n}():\n    assert parse('x') == {n}\n```"


test_code.__test__ = False
REPLIES = [test_code(n) for n in range(20)]


def project(tmp_path, files=None):
    files = files or {"pkg/__init__.py": "def parse(text):\n    return 1\n", "tests/test_old.py": "def test_a(): ...\n"}
    return write_files(tmp_path / "ws" / "w1", files)


def setup(tmp_path, runs, replies=REPLIES, files=None, installs=True, settings=None, **facts):
    repo = project(tmp_path, files)
    facts = {"exception_type": "ValueError", "error_message": "invalid date string", **facts}
    report = bug_report(title="parse fails", body="`parse` is wrong", issue_number=7, **facts)
    state = RunState(run_id="r", issue_url="u", repo_dir=str(repo), report=report)
    config = Settings(provider="groq", model="m", llm_api_key="k", **(settings or {}))
    llm = FakeLLM(replies) if isinstance(replies, list) else replies
    deps = Deps(llm=llm, sandbox=FakeSandbox(runs, str(repo), installs), settings=config, fetch_issue=None)
    return state, deps


def test_issue_snippet_reproduces_without_the_model(tmp_path):
    state, deps = setup(tmp_path, [MATCH], replies=[], snippets=["from pkg import parse\nparse('31-02')\n"])
    out = reproduce(state, deps)
    assert out["status"] == "reproduced" and deps.llm.calls == 0 and deps.sandbox.run_count == 1
    assert "def test_kulp_issue" in out["test"].code and out["head_run"] == MATCH
    assert deps.sandbox.codes == [out["test"].code]  # what ran is what is reported


def test_a_useless_snippet_leads_to_the_model(tmp_path):
    state, deps = setup(tmp_path, [PASSED, MATCH], snippets=["from pkg import parse\nparse('31-02')\n"])
    out = reproduce(state, deps)
    assert out["status"] == "reproduced" and deps.llm.calls > 0


def test_reproduce_stops_after_the_attempt_limit(tmp_path):
    state, deps = setup(tmp_path, [PASSED])
    out = reproduce(state, deps)
    assert out["status"] == "not_reproduced" and "test passed" in out["reason"] and out["test"] is None
    assert deps.sandbox.run_count == 8 == deps.llm.calls


def test_keeps_at_most_three_candidates(tmp_path):
    state, deps = setup(tmp_path, [MATCH])
    out = reproduce(state, deps)
    assert len(out["candidates"]) == 3 == deps.sandbox.run_count and out["test"] == out["candidates"][0]
    assert len(out["candidate_runs"]) == 3 and out["head_run"] == out["candidate_runs"][0]


def test_tests_matching_the_message_come_first(tmp_path):
    replies = [test_code(1), "YES", "YES", "YES", test_code(2), test_code(3)]
    state, deps = setup(tmp_path, [ODD, MATCH, MATCH], replies=replies)
    out = reproduce(state, deps)
    assert "test_2" in out["test"].code and out["head_run"] == MATCH
    assert [c.code.count("test_1") for c in out["candidates"]] == [0, 0, 1]


def test_no_prompt_exceeds_the_budget(tmp_path):
    big = "def parse(text):\n" + "    x = 1\n" * 3_000
    state, deps = setup(tmp_path, [PASSED], files={"pkg/__init__.py": big}, settings={"context_chars": 3_000})
    state.report.body = "`parse` " + "y" * 20_000
    reproduce(state, deps)
    assert max(map(len, deps.llm.prompts)) <= 3_000
    assert "def parse" in deps.llm.prompts[0] and "```python code block" in deps.llm.prompts[0]


def test_the_prompt_says_what_to_do_and_why_the_last_try_failed(tmp_path):
    state, deps = setup(tmp_path, [PASSED, MATCH], expected="a date", actual="a crash")
    reproduce(state, deps)
    first, second = deps.llm.prompts[:2]
    for part in ["CORRECT behaviour", "a date", "a crash", "ValueError: invalid date string", "from pkg import parse"]:
        assert part in first
    assert "rejected" not in first and "the test passed" in second


@pytest.mark.parametrize("kind, inside", [("ImportError", True), ("ValueError", False)])
def test_import_bugs_get_the_imports_inside_the_test(tmp_path, kind, inside):
    state, deps = setup(tmp_path, [PASSED], exception_type=kind)
    reproduce(state, deps)
    assert ("    from pkg import parse" in deps.llm.prompts[0]) is inside


def test_an_unrunnable_or_repeated_test_is_not_run(tmp_path):
    cheat = "```python\ndef test_a():\n    raise ValueError('invalid date string')\n```"
    state, deps = setup(tmp_path, [PASSED], replies=[cheat, "x", "y", test_code(1), test_code(1)], settings={"attempts": 4})
    out = reproduce(state, deps)
    assert deps.sandbox.run_count == 1 and out["status"] == "not_reproduced"


def test_temperature_rises_after_the_first_try(tmp_path):
    state, deps = setup(tmp_path, [PASSED], settings={"attempts": 3})
    temperatures, original = [], deps.llm.complete
    deps.llm.complete = lambda s, u, name, temperature=0.0: temperatures.append(temperature) or original(s, u, name)
    reproduce(state, deps)
    assert temperatures == [0.0, 0.7, 0.7]


@pytest.mark.parametrize(
    "folders, want",
    [(["tests"], "tests/test_kulp_7.py"), (["test"], "test/test_kulp_7.py"), ([], "test_kulp_7.py")],
)
def test_the_test_goes_where_the_projects_tests_are(tmp_path, folders, want):
    files = {"pkg/__init__.py": "def parse(text): ...\n", **{f"{f}/x.py": "" for f in folders}}
    state, deps = setup(tmp_path, [MATCH], files=files)
    out = reproduce(state, deps)
    assert out["test"].path == want and deps.sandbox.paths[0] == ("w1", want)


def test_reproduce_stops_when_install_fails(tmp_path):
    state, deps = setup(tmp_path, [MATCH], installs=False)
    out = reproduce(state, deps)
    assert out["status"] == "failed" and "install" in out["reason"] and "no matching distribution" in out["reason"]
    assert deps.sandbox.cap_dates[-1] is None  # the install of today was tried too
    assert deps.llm.calls == 0


def test_a_repository_with_nothing_to_import_stops(tmp_path):
    state, deps = setup(tmp_path, [MATCH], files={"README.md": "x"})
    out = reproduce(state, deps)
    assert out["status"] == "failed" and "package" in out["reason"]


class FailsAfter(FakeLLM):
    def complete(self, *args, **kwargs):
        if not self.replies:
            raise LLMError("rate limit")
        return super().complete(*args, **kwargs)


def test_a_provider_failure_keeps_what_was_already_found(tmp_path):
    state, deps = setup(tmp_path, [MATCH], replies=FailsAfter([test_code(1)]))
    assert reproduce(state, deps)["status"] == "reproduced"


def test_a_provider_failure_with_nothing_found_is_an_error(tmp_path):
    state, deps = setup(tmp_path, [MATCH], replies=FailsAfter([]))
    with pytest.raises(LLMError):
        reproduce(state, deps)


def test_a_repeated_test_keeps_the_reason_it_was_rejected(tmp_path):
    state, deps = setup(tmp_path, [PASSED], replies=[test_code(1)] * 8)
    out = reproduce(state, deps)
    assert "already tried" in out["reason"] and "test passed" in out["reason"]
    assert "test passed" in deps.llm.prompts[-1] and deps.sandbox.run_count == 1


def test_a_provider_failure_while_judging_keeps_what_was_already_found(tmp_path):
    # The first test is accepted in code; the second needs the model's vote, which is not there.
    state, deps = setup(tmp_path, [MATCH, ODD], replies=FailsAfter([test_code(1), test_code(2)]))
    out = reproduce(state, deps)
    assert out["status"] == "reproduced" and out["head_run"] == MATCH and len(out["candidates"]) == 1


def test_the_model_sees_the_reporters_own_code_as_well_as_the_summary(tmp_path):
    state, deps = setup(tmp_path, [MATCH], expected="nothing", actual="something")
    state.report.body = "```python\nclass AllowedKeys(set):\n    def __call__(self, key): ...\n```"
    reproduce(state, deps)
    assert "def __call__(self, key)" in deps.llm.prompts[0] and "Expected: nothing" in deps.llm.prompts[0]


def working_release(monkeypatch, *verdicts):
    """A release the reporter says works; each accepted test gets the next verdict there."""
    verdicts, asked = list(verdicts), []
    monkeypatch.setattr("kulp.nodes.reproduce.reported_release", lambda repo, head, version: version and "old")

    def make_evaluator(deps, state):
        def evaluate(sha):
            asked.append(sha)
            verdict = verdicts.pop(0) if len(verdicts) > 1 else verdicts[0]
            if isinstance(verdict, Exception):
                raise verdict
            return verdict

        return evaluate

    monkeypatch.setattr("kulp.nodes.reproduce.make_evaluator", make_evaluator)
    return asked


def test_a_test_that_also_fails_where_it_worked_is_replaced(tmp_path, monkeypatch):
    asked = working_release(monkeypatch, "bad", "good")
    state, deps = setup(tmp_path, [MATCH], worked_in="1.0")
    out = reproduce(state, deps)
    assert ["test_0" in test.code for test in out["candidates"]] == [False, False, False]
    assert "test_1" in out["test"].code and asked == ["old"] * 4
    assert "also fails on version 1.0" in deps.llm.prompts[2]  # the model is told why: after its YES votes


def test_tests_that_all_fail_where_it_worked_are_still_used(tmp_path, monkeypatch):
    working_release(monkeypatch, "bad")  # the reporter may be wrong about the version
    state, deps = setup(tmp_path, [MATCH], worked_in="1.0")
    out = reproduce(state, deps)
    assert out["status"] == "reproduced" and len(out["candidates"]) == 3 and "test_0" in out["test"].code


@pytest.mark.parametrize("verdict", ["good", "skip", RuntimeError("docker is gone")])
def test_only_the_same_failure_on_the_working_release_counts_against_a_test(tmp_path, monkeypatch, verdict):
    working_release(monkeypatch, verdict)
    state, deps = setup(tmp_path, [MATCH], worked_in="1.0")
    out = reproduce(state, deps)
    assert "test_0" in out["test"].code and len(out["candidates"]) == 3


def test_without_a_working_version_nothing_more_is_run(tmp_path, monkeypatch):
    asked = working_release(monkeypatch, "bad")
    state, deps = setup(tmp_path, [MATCH])
    assert reproduce(state, deps)["status"] == "reproduced" and asked == []


def test_a_checkout_that_git_cannot_read_skips_the_check(tmp_path):
    state, deps = setup(tmp_path, [MATCH], worked_in="1.0")  # not a git repository
    assert reproduce(state, deps)["status"] == "reproduced"

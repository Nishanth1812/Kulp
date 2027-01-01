import logging
from pathlib import Path

import pytest

from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import Culprit, ReproTest, RunResult, RunState
from kulp.nodes.fix import explain_fix
from kulp.services.gitrepo import read_file
from kulp.services.llm import LLMError, LLMTimeout
from tests.fixtures.fakes import FakeLLM, FakeSandbox, bug_report, git, make_repo

GOOD = "def add(a, b):\n    return a + b\n\n\ndef double(a):\n    return a * 2\n"
BROKEN = GOOD.replace("a + b", "a - b")
FIXED = "```python\ndef add(a, b):\n    return b + a\n```"
USELESS = "```python\ndef add(a, b):\n    return 0\n```"
WHY = "The commit subtracts where it should add."
FAIL = RunResult(outcome="failed", exception_type="AssertionError", message="assert -1 == 3")
OK = RunResult(outcome="passed", passed=1)
SUITE = RunResult(outcome="passed", passed=5)
TEST = ReproTest(path="tests/test_kulp_1.py", code="def test_kulp_issue():\n    assert add(1, 2) == 3\n")


class Project(FakeSandbox):
    """A sandbox whose results depend on the code of the commit that was checked out."""

    def __init__(self, suite=lambda source: SUITE, installs=lambda source: True):
        super().__init__([OK])
        self.suite, self.installs_it, self.sources = suite, installs, []

    def checkout(self, repo_url, commit):
        self.source = read_file(repo_url, commit, "calc.py").replace("\r\n", "\n")
        self.sources.append(self.source)
        return super().checkout(repo_url, commit)

    def install(self, workspace_id, cap_date=None):
        self.installs = self.installs_it(self.source)
        return super().install(workspace_id, cap_date)

    def run_test(self, workspace_id, path, code=None, timeout_s=300):
        self.paths.append((path, timeout_s))
        if path == ".":
            return self.suite(self.source)
        assert code == TEST.code
        return OK if "a + b" in self.source or "b + a" in self.source else FAIL


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2022-01-15T00:00:00+00:00")
    repo, shas = make_repo(tmp_path / "repo", [{"calc.py": GOOD}, {"calc.py": BROKEN}, {"README.md": "later\n"}])
    return RunState(
        run_id="r", issue_url="u", repo_dir=str(repo), head_sha=shas[-1], status="culprit_found",
        report=bug_report(title="add subtracts", summary="add(1, 2) gives -1"), test=TEST, head_run=FAIL,
        culprit=Culprit(sha=shas[1], subject="change add", diff="-    return a + b\n+    return a - b"),
    )  # fmt: skip


def deps(replies, sandbox=None, attempts=2, **env):
    settings = Settings.from_env(
        {"KULP_PROVIDER": "groq", "KULP_MODEL": "m", "GROQ_API_KEY": "k", "KULP_ATTEMPTS": str(attempts), **env}
    )
    return Deps(llm=FakeLLM(replies), sandbox=sandbox or Project(), settings=settings, fetch_issue=None)


def text(fix):
    return fix.files["calc.py"].replace("\r\n", "\n")


def test_model_fix_preferred_when_it_passes(state):
    used = deps([WHY, FIXED])
    out = explain_fix(state, used)
    assert out["fix"].source == "model" and text(out["fix"]) == GOOD.replace("a + b", "b + a")
    assert out["test_after"] == OK and out["suite_note"] == "the project's tests pass with the fix"
    assert out["explanation"] == f"{WHY}\n\nChanged: `calc.py:1` (add)"
    assert out["model_explained"] is True
    assert used.llm.calls == 2 and used.sandbox.sources[0] == BROKEN  # the tests are run on HEAD first
    assert (".", 1800) in used.sandbox.paths
    assert used.sandbox.cap_dates == ["2022-01-15T00:00:00Z"] * 2  # the packages of HEAD's date
    assert used.sandbox.removed == ["w1", "w1"]
    assert git(Path(state.repo_dir), "status", "--porcelain") == ""


def test_revert_offered_when_no_model_fix_passes(state):
    out = explain_fix(state, deps([WHY, USELESS, "I cannot.", "Still cannot."]))
    assert out["fix"].source == "revert" and text(out["fix"]) == GOOD


def test_a_revert_that_leaves_part_of_the_commit_says_so(state, tmp_path):
    before, after = {"calc.py": GOOD, "table.cfg": "1\n"}, {"calc.py": BROKEN, "table.cfg": "2\n"}
    repo, shas = make_repo(tmp_path / "mixed", [before, after])
    state.repo_dir, state.head_sha, state.culprit.sha = str(repo), shas[1], shas[1]
    out = explain_fix(state, deps([WHY, "I cannot.", "Still cannot.", "No.", "No."]))
    assert out["fix"].source == "revert"
    assert out["suite_note"].endswith("; it leaves these files of the commit as they are: table.cfg")


def test_a_rejected_reply_is_told_why(state):
    used = deps([WHY, USELESS, FIXED])
    assert explain_fix(state, used)["fix"].source == "model"
    assert "rejected: the test still does not pass (failed AssertionError" in used.llm.prompts[2]


def test_the_log_says_why_each_attempt_was_rejected(state, caplog):
    caplog.set_level(logging.INFO, logger="kulp")
    explain_fix(state, deps([WHY, "I cannot.", "Still cannot.", USELESS]))
    said = [line.strip() for line in caplog.messages if "rejected:" in line]
    assert said[0] == "rejected: the reply had no Python code block"
    assert said[1].startswith("rejected: the test still does not pass (failed AssertionError")
    assert len(said) == 2 and all("\n" not in line for line in said)  # the undo passed


def test_the_function_the_commit_added_most_to_is_tried_first(state, tmp_path):
    # There are only so many attempts, and a commit can touch more functions than that.
    good = "def small(a):\n    return a\n\n\ndef add(a, b):\n    return a + b\n"
    bad = "def small(a):\n    return a or a\n\n\ndef add(a, b):\n    x = a\n    y = b\n    return x - y\n"
    repo, shas = make_repo(tmp_path / "two", [{"calc.py": good}, {"calc.py": bad}])
    state.repo_dir, state.head_sha, state.culprit.sha = str(repo), shas[1], shas[1]
    used = deps([WHY, FIXED], attempts=1)
    out = explain_fix(state, used)
    assert '<function file="calc.py">\ndef add' in used.llm.prompts[1] and out["fix"].source == "model"
    assert out["explanation"].endswith("Changed: `calc.py:5` (add), `calc.py:1` (small)")


def test_a_reply_for_another_changed_function_is_put_there(state, tmp_path):
    # A model often rewrites the function it thinks is at fault instead of the one it was asked about.
    good = "def small(a):\n    return a\n\n\ndef add(a, b):\n    return a + b\n"
    bad = "def small(a):\n    x = a\n    y = x\n    return y\n\n\ndef add(a, b):\n    return a - b\n"
    repo, shas = make_repo(tmp_path / "two", [{"calc.py": good}, {"calc.py": bad}])
    state.repo_dir, state.head_sha, state.culprit.sha = str(repo), shas[1], shas[1]
    used = deps([WHY, FIXED], attempts=1)
    out = explain_fix(state, used)
    assert '<function file="calc.py">\ndef small' in used.llm.prompts[1]
    assert out["fix"].source == "model" and text(out["fix"]) == bad.replace("a - b", "b + a")


def test_a_reply_that_could_belong_to_two_functions_is_refused(state, tmp_path):
    source = "class A:\n    def f(self):\n        return {0}\n\n\nclass B:\n    def f(self):\n        return {0}\n\n\n"
    source += "def add(a, b):\n    x = a{1}\n    y = b\n    return x {2} y\n"  # changed most, so asked first
    repo, shas = make_repo(tmp_path / "two", [{"calc.py": source.format(1, "", "+")}, {"calc.py": source.format(2, " + 0", "-")}])
    state.repo_dir, state.head_sha, state.culprit.sha = str(repo), shas[1], shas[1]
    used = deps([WHY, "```python\ndef f(self):\n    return 1\n```"], attempts=1)
    explain_fix(state, used)
    assert "def add" in used.llm.prompts[1] and len(used.sandbox.sources) == 2  # HEAD and the undo: the reply was never run


def test_the_explanation_is_told_which_way_round_the_commit_goes(state):
    used = deps([WHY, FIXED])
    explain_fix(state, used)
    assert "did not happen before this commit" in used.llm.prompts[0]


def test_a_reply_that_cannot_be_used_is_told_why_and_not_run(state):
    used = deps([WHY, "```python\ndef other(): ...\n```", FIXED])
    explain_fix(state, used)
    assert "rejected: reply with the function add and nothing else" in used.llm.prompts[2]
    assert len(used.sandbox.sources) == 2  # HEAD and the second reply


def test_the_same_change_is_run_once(state):
    used = deps([WHY, USELESS, USELESS, USELESS], attempts=3)
    explain_fix(state, used)
    assert len(used.sandbox.sources) == 3  # HEAD, the useless change, the revert


def test_the_prompt_has_what_is_needed_to_rewrite(state):
    used = deps([WHY, FIXED])
    explain_fix(state, used)
    prompt = used.llm.prompts[1]
    for part in ("return a - b", TEST.code, "assert -1 == 3", '<function file="calc.py">'):
        assert part in prompt
    assert "def double" not in prompt.split("<change>")[0]  # the diff may show its neighbours


@pytest.mark.parametrize("size", [1000, 1500, 12_000])
def test_prompts_fit_the_context(state, size):
    used = deps([WHY, FIXED], KULP_CONTEXT_CHARS=str(size))
    state.culprit.diff = "x" * 20_000
    state.report.summary = "y" * 20_000
    explain_fix(state, used)
    assert used.llm.prompts and all(len(prompt) <= size - 200 for prompt in used.llm.prompts)


def test_a_function_too_long_to_show_is_not_rewritten(state, tmp_path):
    long = "def add(a, b):\n" + "    a = a\n" * 100 + "    return a - b\n"
    repo, shas = make_repo(tmp_path / "long", [{"calc.py": long.replace("a - b", "a + b")}, {"calc.py": long}])
    state.repo_dir, state.head_sha, state.culprit.sha = str(repo), shas[1], shas[1]
    used = deps([WHY], KULP_CONTEXT_CHARS="1000")
    assert explain_fix(state, used)["fix"].source == "revert" and used.llm.calls == 1


def test_pre_existing_suite_failures_are_allowed(state):
    old = RunResult(outcome="failed", passed=5, failed_ids=["t::old"])
    out = explain_fix(state, deps([WHY, FIXED], Project(suite=lambda source: old)))
    assert out["fix"].source == "model"
    assert out["suite_note"] == "1 of the project's tests already failed before the fix, and it adds no new failure"


@pytest.mark.parametrize(
    "after, why",
    [
        (RunResult(outcome="failed", passed=5, failed_ids=["t::new"]), "it breaks t::new"),
        (RunResult(outcome="passed", passed=4), "fewer of the project's tests pass with it"),
        (RunResult(outcome="timeout"), "the project's tests did not finish with it"),
        (RunResult(outcome="error"), "fewer of the project's tests pass with it"),
    ],
)
def test_no_fix_when_every_candidate_does_harm(state, after, why):
    sandbox = Project(suite=lambda source: SUITE if source == BROKEN else after)
    out = explain_fix(state, deps([WHY, FIXED, USELESS], sandbox))
    assert out["fix"] is None and out["test_after"] is None
    assert out["suite_note"] == f"no fix passed; the last one tried: {why}"


@pytest.mark.parametrize("before", [RunResult(outcome="error"), RunResult(outcome="timeout")])
def test_unrunnable_suite_means_no_fix_and_says_so(state, before):
    used = deps([WHY], Project(suite=lambda source: before))
    out = explain_fix(state, used)
    assert out["fix"] is None and "the project's tests could not be run on HEAD" in out["suite_note"]
    assert used.llm.calls == 1 and out["explanation"].startswith(WHY)


def test_head_that_cannot_be_installed_means_no_fix(state):
    out = explain_fix(state, deps([WHY], Project(installs=lambda source: False)))
    assert out["fix"] is None and "HEAD could not be installed" in out["suite_note"]


def test_the_test_must_pass_every_time(state):
    class Flaky(Project):
        def run_test(self, workspace_id, path, code=None, timeout_s=300):
            result = super().run_test(workspace_id, path, code, timeout_s)
            if path != "." and result == OK:
                self.passes = getattr(self, "passes", 0) + 1
                return OK if self.passes % 2 else FAIL
            return result

    out = explain_fix(state, deps([WHY, FIXED, FIXED], Flaky()))
    assert out["fix"] is None


@pytest.mark.parametrize("reply", ["", "The bug is at calc.py:999.", "```python\nx\n```"])
def test_unusable_explanation_falls_back_to_a_template(state, reply):
    out = explain_fix(state, deps([reply, reply, FIXED]))
    assert out["explanation"] == f"Commit {state.culprit.sha[:12]} changed `calc.py:1` (add)."
    assert out["model_explained"] is False


def test_a_commit_that_changes_no_function_still_gets_the_revert(state, tmp_path):
    repo, shas = make_repo(tmp_path / "plain", [{"calc.py": "S = 'a + b'\n"}, {"calc.py": "S = 'a - b'\n"}])
    state.repo_dir, state.head_sha, state.culprit.sha = str(repo), shas[1], shas[1]
    used = deps([""] * 2)
    out = explain_fix(state, used)
    assert out["explanation"] == f"Commit {shas[1][:12]} changed no Python function."
    assert out["fix"].source == "revert" and used.llm.calls == 2


def test_a_model_that_cannot_be_reached_still_gets_the_revert(state):
    used = deps([])

    def down(*args, **kwargs):
        raise LLMError("RateLimitError")

    used.llm.complete = down
    out = explain_fix(state, used)
    assert out["fix"].source == "revert" and out["explanation"].startswith("Commit ")


def never_answers(used, *calls):
    """Make those model calls, counted from 1, time out. Returns a list with one entry per call made."""
    answer, made = used.llm.complete, []

    def complete(*args, **kwargs):
        made.append(args)
        if len(made) in calls:
            raise LLMTimeout("No answer within 600 seconds")
        return answer(*args, **kwargs)

    used.llm.complete = complete
    return made


def test_one_slow_reply_costs_only_its_own_attempt(state):
    used = deps([WHY, FIXED])
    asked = never_answers(used, 2)
    assert explain_fix(state, used)["fix"].source == "model" and len(asked) == 3


def test_two_slow_replies_in_a_row_end_the_model_attempts(state):
    used = deps([WHY, FIXED], attempts=5)
    asked = never_answers(used, 2, 3)
    assert explain_fix(state, used)["fix"].source == "revert" and len(asked) == 3


def test_slow_replies_that_are_apart_do_not_add_up(state):
    used = deps([WHY, USELESS, FIXED], attempts=4)
    asked = never_answers(used, 2, 4)
    assert explain_fix(state, used)["fix"].source == "model" and len(asked) == 5


def test_a_sandbox_that_dies_keeps_the_explanation(state):
    sandbox = Project()

    def dead(*args):
        raise RuntimeError("Docker is not running")

    sandbox.checkout = dead
    out = explain_fix(state, deps([WHY], sandbox))
    assert out["fix"] is None and out["explanation"].startswith(WHY)
    assert out["suite_note"] == "no fix: the search for one failed: RuntimeError: Docker is not running"

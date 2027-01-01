from unittest.mock import Mock

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from kulp import graph
from kulp.deps import Deps
from kulp.models import Culprit, Decision, Fix, ReproTest, RunResult
from tests.fixtures.fakes import MemoryStore, bug_report
from tests.nodes.test_post import FakeGitHub

URL = "https://github.com/o/r/issues/7"
CULPRIT = Culprit(sha="0123456789abcdef", subject="Rename separate()", diff="+x")
FIX = Fix(files={"a.py": "x = 1\n"}, diff="+x = 1", source="model")
APPROVE = Decision(action="approve", comment="looks right")


class Steps:
    """The steps before approval and after it, replaced by ones that say how things went."""

    def __init__(self, monkeypatch, reproduced=True, found=True):
        self.posted, self.explained, self.post_fails = [], 0, 0
        self.reproduced, self.found = reproduced, found
        for name in ("intake", "reproduce", "find_culprit", "explain_fix", "post"):
            monkeypatch.setattr(graph, name, getattr(self, name))
        monkeypatch.setattr(graph, "get_client", Mock())

    def intake(self, state, deps):
        return {"report": bug_report(repo="o/r", issue_number=7, title="parse fails"), "head_sha": "abc123"}

    def reproduce(self, state, deps):
        if not self.reproduced:
            return {"status": "not_reproduced", "reason": "test passed"}
        test = ReproTest(path="tests/test_kulp_7.py", code="def test_a(): boom()")
        return {"status": "reproduced", "test": test, "head_run": RunResult(outcome="failed")}

    def find_culprit(self, state, deps):
        if not self.found:
            return {"status": "not_sure", "reason": "the test is flaky"}
        return {"status": "culprit_found", "culprit": CULPRIT}

    def explain_fix(self, state, deps):
        self.explained += 1
        passed = RunResult(outcome="passed")
        return {"explanation": "It renamed it.", "fix": FIX, "test_after": passed, "suite_note": "the tests pass"}

    def post(self, state, deps):
        if self.post_fails:
            self.post_fails -= 1
            raise RuntimeError("GitHub is down")
        self.posted.append(state.decision)
        return {}


def paused(monkeypatch, **how):
    steps = Steps(monkeypatch, **how)
    deps, saver = Deps(None, None, None, None, store=MemoryStore()), InMemorySaver(serde=graph.SERDE)
    return steps, deps, saver, graph.run(URL, deps, checkpointer=saver)


def test_run_pauses_at_approval(monkeypatch):
    steps, deps, _, state = paused(monkeypatch)
    row = deps.store.get(state.run_id)
    assert state.status == row["status"] == "awaiting_approval" and steps.posted == []
    payload = row["payload"]
    assert (payload["repo"], payload["issue_number"], payload["title"]) == ("o/r", 7, "parse fails")
    assert payload["culprit"]["sha"] == CULPRIT.sha and payload["explanation"] == "It renamed it."
    assert (payload["fix_diff"], payload["fix_source"], payload["suite_note"]) == ("+x = 1", "model", "the tests pass")
    assert payload["test"]["code"] == "def test_a(): boom()" and payload["test_after"]["outcome"] == "passed"
    assert payload["head_run"]["outcome"] == "failed" and payload["head_sha"] == "abc123"
    assert CULPRIT.sha[:12] in payload["comment"] and "It renamed it." in payload["comment"]


def test_resume_without_approval_does_nothing(monkeypatch):
    steps, deps, saver, state = paused(monkeypatch)
    with pytest.raises(ValueError, match="not approved"):
        graph.resume(state.run_id, deps, saver)
    assert steps.posted == [] and deps.store.get(state.run_id)["status"] == "awaiting_approval"


def test_resume_of_an_unknown_run_is_refused(monkeypatch):
    _, deps, saver, _ = paused(monkeypatch)
    with pytest.raises(ValueError, match="there is no run nope"):
        graph.resume("nope", deps, saver)


def test_resume_after_approve_posts_once(monkeypatch):
    steps, deps, saver, state = paused(monkeypatch)
    deps.store.publish = Mock(side_effect=AssertionError("published again"))
    deps.store.decide(state.run_id, APPROVE)
    done = graph.resume(state.run_id, deps, saver)
    assert (done.status, done.decision) == ("approved", APPROVE) and steps.posted == [APPROVE]
    assert steps.explained == 1 and done.fix == FIX


def test_second_resume_is_a_no_op(monkeypatch):
    steps, deps, saver, state = paused(monkeypatch)
    deps.store.decide(state.run_id, APPROVE)
    graph.resume(state.run_id, deps, saver)
    again = graph.resume(state.run_id, deps, saver)
    assert again.status == "approved" and len(steps.posted) == 1


def test_resume_after_crash_in_post_finishes(monkeypatch):
    steps, deps, saver, state = paused(monkeypatch)
    deps.store.decide(state.run_id, APPROVE)
    steps.post_fails = 1
    with pytest.raises(RuntimeError, match="GitHub is down"):
        graph.resume(state.run_id, deps, saver)
    graph.resume(state.run_id, deps, saver)
    assert steps.posted == [APPROVE]


@pytest.mark.parametrize(
    "second,posted",
    [(Decision(action="approve", comment="reworded"), True), (Decision(action="reject", comment=""), False)],
)
def test_a_decision_changed_after_a_failed_post_is_the_one_used(monkeypatch, second, posted):
    steps, deps, saver, state = paused(monkeypatch)
    deps.store.decide(state.run_id, APPROVE)
    steps.post_fails = 1
    with pytest.raises(RuntimeError):
        graph.resume(state.run_id, deps, saver)
    deps.store.reopen(state.run_id)
    with pytest.raises(ValueError, match="not approved"):
        graph.resume(state.run_id, deps, saver)
    deps.store.decide(state.run_id, second)
    done = graph.resume(state.run_id, deps, saver)
    assert done.decision == second and steps.posted == ([second] if posted else [])


def test_reject_ends_without_posting(monkeypatch):
    steps, deps, saver, state = paused(monkeypatch)
    deps.store.decide(state.run_id, Decision(action="reject", comment=""))
    done = graph.resume(state.run_id, deps, saver)
    assert done.status == "rejected" and steps.posted == []
    assert graph.resume(state.run_id, deps, saver).status == "rejected" and steps.posted == []


def test_not_sure_still_asks_approval_without_fix(monkeypatch):
    steps, deps, _, state = paused(monkeypatch, found=False)
    payload = deps.store.get(state.run_id)["payload"]
    assert state.status == "awaiting_approval" and steps.explained == 0
    assert payload["culprit"] is None and payload["fix_diff"] is None and payload["reason"] == "the test is flaky"
    assert "Could not say which commit" in payload["comment"] and "the test is flaky" in payload["comment"]


def test_not_reproduced_creates_no_review(monkeypatch):
    steps, deps, _, state = paused(monkeypatch, reproduced=False)
    assert state.status == "not_reproduced" and deps.store.rows == {} and steps.posted == []


@pytest.mark.parametrize("found", [True, False])
def test_without_a_database_the_run_ends_without_asking(monkeypatch, found):
    steps = Steps(monkeypatch, found=found)
    state = graph.run(URL, Deps(None, None, None, None))
    assert state.status == ("culprit_found" if found else "not_sure") and steps.explained == int(found)
    assert steps.posted == []


def test_approving_posts_the_comment(monkeypatch):
    real_post = graph.post
    _, deps, saver, state = paused(monkeypatch)
    monkeypatch.setattr(graph, "post", real_post)
    deps.github = github = FakeGitHub()
    deps.store.decide(state.run_id, APPROVE)
    done = graph.resume(state.run_id, deps, saver)
    assert github.sent == [f"looks right\n\n<!-- kulp-run:{state.run_id}:{state.post_key} -->"]
    row = deps.store.get(state.run_id)
    assert done.status == row["status"] == "posted" and done.posted_url == row["url"] != ""

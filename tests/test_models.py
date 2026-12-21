import pytest

from kulp.models import BugReport, ReproTest, RunResult, RunState


def test_run_state_round_trips_json():
    state = RunState(
        run_id="r1",
        issue_url="u",
        report=BugReport(
            repo="a/b", issue_number=1, title="t", body="b", summary="s", expected="e", actual="a"
        ),
        head_run=RunResult(outcome="failed", exception_type="ValueError"),
        candidates=[ReproTest(path="tests/test_kulp_1.py", code="pass")],
    )
    assert RunState.model_validate_json(state.model_dump_json()) == state


def test_new_run_is_running_with_nothing_found():
    state = RunState(run_id="r1", issue_url="u")
    assert (state.status, state.report, state.candidates) == ("running", None, [])


def test_unknown_status_is_rejected():
    with pytest.raises(ValueError):
        RunState(run_id="r1", issue_url="u", status="done")


def test_unknown_outcome_is_rejected():
    with pytest.raises(ValueError):
        RunResult(outcome="ok")

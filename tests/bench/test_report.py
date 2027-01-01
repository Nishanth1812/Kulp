"""The numbers, computed from the results and nothing else."""

import pytest

from bench.dataset import Entry
from bench.report import failure_cause, gap, metrics, render
from bench.run import Result
from kulp.models import ReproTest

WEAK, STRONG = "openrouter:weak:free", "openrouter:strong:free"
RIGHT, WRONG = "a" * 40, "b" * 40


def entry(number, **fields) -> Entry:
    known = {
        "id": f"o-r-{number}", "issue_url": f"https://github.com/o/r/issues/{number}", "head_sha": "1" * 40,
        "culprit_sha": RIGHT, "fix_sha": "2" * 40, "as_of": "2024-03-01T00:00:00Z",
        "test": ReproTest(path="tests/test_kulp_bench.py", code="def test_x():\n    pass\n"),
        "verified_by_hand": True,
        "confirmed": True,
    }  # fmt: skip
    return Entry(**{**known, **fields})


def result(number, system="kulp", model=WEAK, **fields) -> Result:
    known = {"id": f"o-r-{number}", "system": system, "model": model, "run_id": "x", "reproduced": False}
    return Result(**{**known, **fields})


CASES = [entry(number) for number in range(1, 5)]
SAMPLE = [
    result(1, reproduced=True, fail_to_pass=True, culprit_sha=RIGHT, cost_usd=0.5,
           commits=[("c1", False, True), ("c2", True, True)]),
    result(2, reproduced=True, fail_to_pass=False, culprit_sha=WRONG, cost_usd=0.25, commits=[("c3", False, False)]),
    result(3, reproduced=True, fail_to_pass=True, cost_usd=0.0, reason="found no release where the test passes"),
    result(4, cost_usd=0.25, reason="no test failed the way the issue describes"),
]  # fmt: skip


def test_metrics_on_fixed_sample():
    assert metrics(SAMPLE, CASES)[("kulp", WEAK)] == {
        "cases": 4,
        "reproduction": 0.5,
        "false_reproduction": 0.25,
        "culprit_accuracy": 0.25,
        "wrong_culprit": 0.25,
        "build_recovery": 0.5,
        "cost": 0.25,
    }


def test_a_system_is_not_scored_on_what_it_does_not_do():
    found = metrics([result(1, "llm_rank", culprit_sha=RIGHT), result(1, "bare", reproduced=True)], CASES[:1])
    assert found[("llm_rank", WEAK)]["reproduction"] is None and found[("llm_rank", WEAK)]["culprit_accuracy"] == 1
    assert found[("bare", WEAK)]["culprit_accuracy"] is None and found[("bare", WEAK)]["false_reproduction"] == 1


def test_empty_denominator_is_none():
    found = metrics([result(1)], CASES)[("kulp", WEAK)]
    assert found["build_recovery"] is None and found["cost"] is None
    assert metrics([], CASES) == {}


def test_infra_errors_and_unknown_cases_are_excluded():
    broken = result(2, infra_error=True, reason="429")
    assert metrics([SAMPLE[0], broken, result(99)], CASES)[("kulp", WEAK)]["cases"] == 4  # the three with no answer are unsolved


def test_not_sure_is_not_counted_as_wrong():
    found = metrics([result(1, reproduced=True, fail_to_pass=True, reason="not sure")], CASES)[("kulp", WEAK)]
    assert (found["culprit_accuracy"], found["wrong_culprit"]) == (0, 0)


def test_gap_uses_only_cases_both_models_finished():
    rows = [
        result(1, culprit_sha=RIGHT, fail_to_pass=True, reproduced=True),
        result(2, culprit_sha=RIGHT, fail_to_pass=True, reproduced=True),  # the strong model never got to it
        result(1, model=STRONG, culprit_sha=WRONG),
        result(3, model=STRONG, infra_error=True),
        result(3, culprit_sha=RIGHT),
    ]
    found = gap(rows, CASES, WEAK, STRONG)
    assert found["cases"] == 1
    assert (found["reproduction"], found["culprit_accuracy"], found["wrong_culprit"]) == (1, 1, -1)


def test_no_shared_cases_means_no_gap():
    found = gap([result(1)], CASES, WEAK, STRONG)
    assert found["cases"] == 0 and found["culprit_accuracy"] is None


@pytest.mark.parametrize(
    "row, cause",
    [
        (result(1, reproduced=True, fail_to_pass=True, culprit_sha=RIGHT), ""),
        (result(1), "not_reproduced"),
        (result(1, reason="could not install the project: x"), "install_failed"),
        (result(1, "plain_bisect", culprit_sha=WRONG), "wrong_culprit"),
        (result(1, "llm_rank", reason="no good point: Kulp found no release"), "no_good_point"),
        (result(1, fail_to_pass=True, reason="the test is flaky: it passed in some runs"), "flaky"),
        (result(1, fail_to_pass=True, reason="the suspect could not be undone: the revert conflicts"), "revert_conflict"),
        (result(1, fail_to_pass=True, reason="3 of the commits tried could not be installed"), "install_failed"),
        (result(1, fail_to_pass=True, reason="gave up after 40 checks"), "other"),
        (result(1, "bare", fail_to_pass=True, reproduced=True), ""),
    ],
)
def test_each_failure_has_one_cause(row, cause):
    assert failure_cause(row, entry(1)) == cause


def test_report_says_when_cases_are_not_hand_checked():
    text = render(SAMPLE, [entry(number, verified_by_hand=number > 2) for number in range(1, 5)], WEAK, STRONG)
    assert "Provisional" in text and "2 of the 4 cases" in text
    assert "| kulp | openrouter:weak:free | 4 | 50% | 25% | 25% | 25% | 50% | $0.25 |" in text
    assert "no_good_point | 1" in text and "Provisional" not in render(SAMPLE, CASES, WEAK, STRONG)


def test_report_splits_commits_by_whether_undoing_confirmed_the_case():
    cases = [entry(1), entry(2, confirmed=False), entry(3, confirmed=False)]
    rows = [result(1, culprit_sha=RIGHT), result(2), result(3, culprit_sha=WRONG), result(1, "bare")]
    text = render(rows, cases, WEAK, STRONG)
    assert "| kulp | openrouter:weak:free | 1 of 1 | 0 of 1 | 0 of 2 | 1 of 2 |" in text
    assert "| bare | openrouter:weak:free | 0 of" not in text
    assert "by how the case" not in render(rows[:1], [entry(1)], WEAK, STRONG)


def test_a_case_with_no_answer_counts_against_the_score_and_is_named():
    cases = [entry(1), entry(2)]
    only = [result(1, culprit_sha=cases[0].culprit_sha, fail_to_pass=True)]
    found = metrics(only, cases)[("kulp", WEAK)]
    assert (found["cases"], found["culprit_accuracy"], found["reproduction"]) == (2, 0.5, 0.5)
    assert "no answer for 1 cases" in render(only, cases, WEAK, STRONG)
    assert "Incomplete" not in render(only, cases[:1], WEAK, STRONG)

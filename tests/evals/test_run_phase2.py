"""The scoring and resuming of the Phase 2 acceptance run. No model, network or Docker."""

import json
import subprocess

import pytest

from evals import run_phase2

SHA = "4cd691f3c3e342f842629a1328a9d12f10af4755"
CASE = {"issue": "https://github.com/o/r/issues/7", "ref": "a" * 40, "culprit": SHA}


@pytest.mark.parametrize(
    "code, output, verdict",
    [
        (0, "Culprit: 4cd691f3c3e3 Added a thing\nCommit: x", "right"),
        (0, "Culprit: 0123456789ab Something else\n", "wrong"),
        (2, "Not sure: the search failed\n", "not sure"),
        (2, "Could not reproduce: no test failed\n", "not sure"),
        (1, "", "error"),
        (0, "", "error"),
        (2, "Not sure: the test says\nCulprit: 0123456789ab x\n", "not sure"),  # text in the test is not the answer
    ],
)
def test_score(code, output, verdict):
    assert run_phase2.score(code, output, SHA) == verdict


@pytest.fixture
def one_case(tmp_path, monkeypatch):
    """One case, with `kulp run` replaced by a stand-in that answers as told."""
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps([CASE]), "utf-8")
    monkeypatch.setattr(run_phase2, "CASES", cases)
    calls, answers = [], []

    def fake_run(command, env, stdout, stderr, encoding, timeout):
        calls.append((command[3:], env["KULP_MODEL"]))
        code, output = answers.pop(0)
        if code is None:
            raise subprocess.TimeoutExpired(command, timeout)
        stderr.write("Error: rate limited\n")
        return subprocess.CompletedProcess(command, code, output)

    monkeypatch.setattr(run_phase2.subprocess, "run", fake_run)
    return calls, answers


def test_a_finished_case_is_not_run_again(one_case, tmp_path, capsys):
    calls, answers = one_case
    answers.append((0, "Culprit: 4cd691f3c3e3 Added a thing\n"))
    run_phase2.main("some/model:free", tmp_path / "out")
    run_phase2.main("some/model:free", tmp_path / "out")
    assert calls == [(["run", CASE["issue"], "--ref", CASE["ref"]], "some/model:free")]
    assert "1 right, 0 wrong, 0 not sure, 0 error (of 1)" in capsys.readouterr().out


def test_an_error_is_recorded_with_its_reason_and_retried(one_case, tmp_path):
    calls, answers = one_case
    answers.extend([(1, ""), (None, ""), (2, "Not sure: no good release\n")])
    out = tmp_path / "out"
    for _ in range(3):
        run_phase2.main("m", out)
    rows = [json.loads(line) for line in (out / "results.jsonl").read_text("utf-8").splitlines()]
    assert [(row["verdict"], row["answer"]) for row in rows] == [
        ("error", "Error: rate limited"),
        ("error", "Error: ran out of time"),
        ("not sure", "Not sure: no good release"),
    ]
    assert len(calls) == 3
    assert (out / "r-7.out").exists()

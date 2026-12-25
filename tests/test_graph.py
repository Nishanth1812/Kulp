from unittest.mock import Mock

import pytest

from kulp import graph
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import RunResult
from tests.fixtures.fakes import FakeLLM, FakeSandbox, write_files

URL = "https://github.com/o/r/issues/7"
MATCH = RunResult(outcome="failed", exception_type="ValueError", message="ValueError: invalid date string")
ISSUE = {
    "title": "parse fails",
    "body": "```python\nfrom pkg import parse\nparse('31-02')\n```\nValueError: invalid date string",
    "comments": [],
}
SUMMARY = "SUMMARY: parse fails\nEXPECTED: a date\nACTUAL: an error\nWORKED_IN: NONE"


@pytest.fixture
def flushed(monkeypatch):
    client = Mock()
    monkeypatch.setattr(graph, "get_client", lambda: client)
    return client.flush


def fake_deps(tmp_path, runs=(MATCH,), installs=True, fetch_issue=lambda *args: ISSUE):
    repo = write_files(tmp_path / "ws" / "w1", {"pkg/__init__.py": "def parse(text):\n    return 1\n"})
    reply = "```python\nfrom pkg import parse\ndef test_a():\n    assert parse('x') == 2\n```"
    return Deps(
        llm=FakeLLM([SUMMARY] + [reply] * 8),
        sandbox=FakeSandbox(list(runs), str(repo), installs),
        settings=Settings(provider="groq", model="m", llm_api_key="k"),
        fetch_issue=fetch_issue,
    )


def test_graph_reproduces(tmp_path, flushed):
    state = graph.run(URL, fake_deps(tmp_path))
    assert state.status == "reproduced" and "def test_kulp_issue" in state.test.code
    assert state.report.exception_type == "ValueError" and state.head_sha == "abc123"
    assert flushed.called


def test_graph_says_when_it_cannot_reproduce(tmp_path, flushed):
    state = graph.run(URL, fake_deps(tmp_path, runs=[RunResult(outcome="passed")]))
    assert state.status == "not_reproduced" and "test passed" in state.reason and state.test is None


def test_graph_reports_a_project_that_does_not_install(tmp_path, flushed):
    state = graph.run(URL, fake_deps(tmp_path, installs=False))
    assert state.status == "failed" and "no matching distribution" in state.reason


def test_the_given_commit_is_checked_out(tmp_path, flushed):
    deps = fake_deps(tmp_path)
    graph.run(URL, deps, ref="0ddba11")
    assert deps.sandbox.checkouts == [("https://github.com/o/r", "0ddba11")]


def test_every_run_has_its_own_id(tmp_path, flushed):
    first, second = graph.run(URL, fake_deps(tmp_path / "a")), graph.run(URL, fake_deps(tmp_path / "b"))
    assert first.run_id and first.run_id != second.run_id


def test_an_error_in_a_step_reaches_the_caller_and_the_trace_is_still_sent(tmp_path, flushed):
    def fetch_issue(*args):
        raise RuntimeError("GitHub said no")

    with pytest.raises(RuntimeError, match="GitHub said no"):
        graph.run(URL, fake_deps(tmp_path, fetch_issue=fetch_issue))
    assert flushed.called


def test_trace_is_flushed_even_if_the_graph_cannot_be_built(tmp_path, monkeypatch, flushed):
    monkeypatch.setattr(graph, "build_graph", Mock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        graph.run(URL, fake_deps(tmp_path))
    assert flushed.called

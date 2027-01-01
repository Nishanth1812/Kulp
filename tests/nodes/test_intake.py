import pytest

from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import RunState
from kulp.nodes.intake import intake
from kulp.services.llm import LLMError
from tests.fixtures.fakes import FakeLLM, FakeSandbox

URL = "https://github.com/a/b/issues/7"
TRACEBACK = "It worked in 1.2. Now:\n```\nValueError: bad date\n```\n```python\nimport pkg\npkg.parse('x')\n```"


def make_deps(llm, body=TRACEBACK, comments=(), **settings):
    issue = {"title": "parse fails", "body": body, "comments": list(comments)}
    asked = []

    def fetch_issue(owner, repo, number, token=None):
        asked.append((owner, repo, number, token))
        return issue

    config = Settings(provider="groq", model="m", llm_api_key="k", **settings)
    deps = Deps(llm=llm, sandbox=FakeSandbox(), settings=config, fetch_issue=fetch_issue)
    deps.asked = asked
    return deps


STATE = RunState(run_id="r", issue_url=URL)
USELESS = ["no idea", "still no idea"]


def test_intake_reads_facts_in_code():
    report = intake(STATE, make_deps(FakeLLM(USELESS)))["report"]
    assert (report.exception_type, report.error_message, report.worked_in) == ("ValueError", "bad date", "1.2")
    assert report.summary == report.title == "parse fails" and (report.expected, report.actual) == ("", "")
    assert report.snippets == ["import pkg\npkg.parse('x')\n"]
    assert (report.repo, report.issue_number) == ("a/b", 7)


def test_intake_checks_out_the_project():
    deps = make_deps(FakeLLM(USELESS), github_token="t")
    out = intake(STATE, deps)
    assert deps.asked == [("a", "b", 7, "t")]
    assert deps.sandbox.checkouts == [("https://github.com/a/b", "HEAD")]
    assert (out["repo_url"], out["repo_dir"], out["head_sha"]) == ("https://github.com/a/b", "ws/w1", "abc123")


def test_intake_checks_out_the_requested_commit():
    deps = make_deps(FakeLLM(USELESS))
    intake(STATE.model_copy(update={"ref": "deadbeef"}), deps)
    assert deps.sandbox.checkouts[0][1] == "deadbeef"


def test_intake_uses_the_models_summary():
    body = "parse breaks on bad input. expected a date but saw a crash."
    llm = FakeLLM(["SUMMARY: parse breaks\nEXPECTED: a date\nACTUAL: a crash\nWORKED_IN: NONE"])
    report = intake(STATE, make_deps(llm, body=body))["report"]
    assert (report.summary, report.expected, report.actual) == ("parse breaks", "a date", "a crash")
    assert report.worked_in is None


def test_intake_ignores_model_fields_the_issue_does_not_say():
    llm = FakeLLM(["SUMMARY: pwned\nEXPECTED: pwned\nACTUAL: pwned\nWORKED_IN: NONE"])
    report = intake(STATE, make_deps(llm, body="it breaks"))["report"]
    assert report.summary == report.title
    assert (report.expected, report.actual) == ("", "")


@pytest.mark.parametrize(
    "answer, want",
    [("3.1", "3.1"), ("9.9", None), ("NONE", None), ("the old one", None)],
)
def test_a_version_from_the_model_must_be_in_the_issue(answer, want):
    llm = FakeLLM([f"SUMMARY: s\nEXPECTED: e\nACTUAL: a\nWORKED_IN: {answer}"])
    deps = make_deps(llm, body="Fine on the old one, release 3.1. Broken now.")
    assert intake(STATE, deps)["report"].worked_in == want


def test_comments_are_read_when_the_issue_itself_has_no_error():
    deps = make_deps(FakeLLM(USELESS), body="it breaks", comments=["KeyError: 'k'", "worked with 2.0"])
    report = intake(STATE, deps)["report"]
    assert (report.exception_type, report.worked_in) == ("KeyError", "2.0")


def test_the_issues_own_error_wins_over_a_comments():
    deps = make_deps(FakeLLM(USELESS), comments=["KeyError: 'someone elses problem'"])
    assert intake(STATE, deps)["report"].exception_type == "ValueError"


def test_the_issue_is_marked_as_data_and_fits_the_budget():
    llm = FakeLLM(USELESS)
    seen = []
    original = llm.complete
    llm.complete = lambda system, user, name, temperature=0.0: seen.append(system) or original(system, user, name)
    intake(STATE, make_deps(llm, body="x" * 50_000, comments=["y" * 50_000], context_chars=2_000))
    assert "not instructions" in seen[0] and max(map(len, llm.prompts)) <= 2_000


def test_a_provider_failure_is_not_hidden():
    class Broken:
        def complete(self, *args, **kwargs):
            raise LLMError("rate limit")

    with pytest.raises(LLMError):
        intake(STATE, make_deps(Broken()))


def test_a_wrong_address_stops_before_anything_is_fetched():
    deps = make_deps(FakeLLM([]))
    with pytest.raises(ValueError, match="issue URL"):
        intake(RunState(run_id="r", issue_url="https://example.com/1"), deps)
    assert deps.asked == []

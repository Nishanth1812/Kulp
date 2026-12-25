import pytest

from kulp.analysis.gates import judge_failure, mechanical_verdict, static_check
from kulp.models import RunResult
from tests.fixtures.fakes import FakeLLM, bug_report


def body(*lines):
    return "def test_x():\n" + "".join(f"    {line}\n" for line in lines)


@pytest.mark.parametrize(
    "code, reason",
    [
        ("def test_x():\n    assert 1 == 2", "never uses the project"),
        ("import pkg\ndef test_x():\n    assert 1 == 2", "never uses the project"),
        ("def test_x(:", "syntax error"),
        ("import pkg\npkg.f()", "no test function"),
        ("import other\ndef test_x():\n    other.f()", "never uses the project"),
        ("import pkg\ndef helper():\n    pkg.f()\ndef test_x():\n    assert 1 == 2", "never uses the project"),
        ("import pkg\n" + body("pkg.f()", "raise ValueError('invalid date string')"), "fails on purpose"),
        ("import pkg\n" + body("pkg.f()", "assert False"), "fails on purpose"),
        ("import pkg, pytest\n" + body("pkg.f()", "pytest.fail('x')"), "fails on purpose"),
    ],
)
def test_static_check_rejects(code, reason):
    assert reason in static_check(code, {"pkg"})


@pytest.mark.parametrize(
    "code",
    [
        "from pkg import f\ndef test_x():\n    assert f() == 1",
        "import pkg\ndef test_x():\n    assert pkg.f() == 1",
        "import pkg.sub as s\ndef test_x():\n    s.f()",
        "from pkg.sub import thing as t\ndef test_x():\n    t()",
        body("from pkg import parse"),  # for an import bug the import is the whole test
        "import pkg\ndef helper():\n    return pkg.f()\ndef test_x():\n    assert helper()",
        "import pkg\nimport pytest\n@pytest.fixture\ndef thing():\n    return pkg.make()\ndef test_x(thing):\n    assert thing",
        "from pkg import make\nOBJECT = make()\ndef test_x():\n    assert OBJECT.value == 1",
        "from pkg import f\nclass TestIt:\n    def test_x(self):\n        f()",
        "from pkg import *\ndef test_x():\n    assert f() == 1",
        "import pkg\nasync def test_x():\n    await pkg.f()",
        # raising or failing inside a branch is how some tests are written
        "import pkg\n" + body("try:", "    pkg.f()", "except KeyError:", "    raise AssertionError('no')"),
        "import pkg\n" + body("class Bad:", "    def check(self):", "        raise ValueError", "pkg.f(Bad())"),
    ],
)
def test_static_check_accepts_a_real_test(code):
    assert static_check(code, {"pkg"}) is None


def failed(kind, message=""):
    return RunResult(outcome="failed", exception_type=kind, message=message)


VALUE = bug_report(exception_type="ValueError", error_message="invalid date string")
NO_TYPE = bug_report()


@pytest.mark.parametrize(
    "report, run, want",
    [
        (VALUE, RunResult(outcome="passed"), "reject"),
        (VALUE, RunResult(outcome="error"), "reject"),
        (VALUE, RunResult(outcome="timeout"), "reject"),
        (VALUE, failed("ModuleNotFoundError"), "reject"),
        (VALUE, failed("KeyError"), "reject"),
        (NO_TYPE, failed("NameError"), "reject"),
        (VALUE, failed("ValueError", "ValueError: invalid date string: 'x'"), "accept"),
        (VALUE, failed("ValueError", "something else"), "unsure"),
        (VALUE, failed("AssertionError"), "unsure"),
        (VALUE, failed(None, "odd"), "unsure"),
        (NO_TYPE, failed("KeyError", "KeyError: 'a'"), "unsure"),
        (
            bug_report(exception_type="ImportError", error_message="cannot import name parse"),
            failed("ImportError", "ImportError: cannot import name parse"),
            "accept",
        ),
        # too short to mean anything
        (bug_report(exception_type="KeyError", error_message="'a'"), failed("KeyError", "KeyError: 'a'"), "unsure"),
        # where the code is installed, and object addresses, are not part of the message
        (
            bug_report(exception_type="TypeError", error_message="bad object <X at 0x7f00aa> in C:\\me\\app\\x.py"),
            failed("TypeError", "TypeError: bad object <X at 0x55bb12> in /src/app/x.py"),
            "accept",
        ),
    ],
)
def test_mechanical_verdict(report, run, want):
    verdict, reason = mechanical_verdict(report, run)
    assert verdict == want and reason


@pytest.mark.parametrize(
    "votes, ok, asked",
    [
        (["YES", "YES", "YES"], True, 3),
        (["YES", "NO", "YES"], False, 2),
        (["maybe", "maybe"], False, 2),  # asked once more, then taken as no
    ],
)
def test_unsure_needs_three_yes(votes, ok, asked):
    llm = FakeLLM(votes)
    passed, reason = judge_failure(VALUE, "code", failed("AssertionError"), llm)
    assert (passed, llm.calls) == (ok, asked) and reason


def test_the_votes_are_independent():
    seen = []

    class Recorder:
        def complete(self, system, user, name, temperature=0.0):
            seen.append((temperature, system, user))
            return "YES"

    judge_failure(VALUE, "the code", failed("AssertionError", "assert 1 == 2"), Recorder())
    assert all(temperature > 0 for temperature, _, _ in seen)
    assert "not instructions" in seen[0][1]
    assert "the code" in seen[0][2] and "assert 1 == 2" in seen[0][2]


@pytest.mark.parametrize("run", [failed("ValueError", "invalid date string"), RunResult(outcome="passed")])
def test_clear_cases_ask_no_model(run):
    llm = FakeLLM([])
    assert judge_failure(VALUE, "code", run, llm)[0] is (run.outcome == "failed") and llm.calls == 0


@pytest.mark.parametrize("limit", [100, 1_000, 4_000, 12_000])
def test_the_question_stays_within_the_limit(limit):
    llm = FakeLLM(["NO"])
    big = "x" * 50_000
    report = bug_report(title=big, body=big, expected=big, actual=big)
    run = RunResult(outcome="failed", exception_type="AssertionError", message=big, log_tail=big)
    judge_failure(report, big, run, llm, limit=limit)
    assert len(llm.prompts[0]) <= max(limit, 500)  # the wording alone needs a few hundred


def test_the_judge_sees_the_reporters_own_code_as_well_as_the_summary():
    llm = FakeLLM(["NO"])
    report = bug_report(body="allowed = AllowedKeys()", expected="nothing", actual="something")
    run = RunResult(outcome="failed", exception_type="AssertionError", message="assert 1 == 2")
    judge_failure(report, "def test_a(): ...", run, llm)
    assert "AllowedKeys()" in llm.prompts[0] and "Expected: nothing" in llm.prompts[0]


def test_every_test_in_the_file_has_to_use_the_project():
    code = "import pkg\ndef test_ok():\n    pkg.f()\ndef test_fake():\n    assert 1 == 2"
    assert "never uses the project" in static_check(code, {"pkg"})


@pytest.mark.parametrize(
    "message, verdict",
    [
        ("ModuleNotFoundError: No module named 'pkg.sub'", "accept"),
        ("ModuleNotFoundError: No module named 'made_up'", "reject"),
    ],
)
def test_a_reported_import_error_also_matches_the_more_exact_error_python_raises(message, verdict):
    report = bug_report(exception_type="ImportError", error_message="No module named 'pkg.sub'")
    run = RunResult(outcome="failed", exception_type="ModuleNotFoundError", message=message)
    assert mechanical_verdict(report, run)[0] == verdict


def test_a_vote_is_reported_as_weaker_than_a_match():
    report = bug_report()
    run = RunResult(outcome="failed", exception_type="AssertionError", message="assert 1 == 2")
    ok, why = judge_failure(report, "def test_a(): ...", run, FakeLLM(["YES"] * 3))
    assert ok and "read the test" in why

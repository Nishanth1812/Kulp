import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from kulp.sandbox.docker import parse_junit

PLUGINS = Path(__file__).parents[2] / "src" / "kulp" / "sandbox"

pytestmark = pytest.mark.skipif(not hasattr(signal, "SIGALRM"), reason="the sandbox is always Linux")


def run(tmp_path, code, within=60):
    (tmp_path / "test_x.py").write_text(code, encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(PLUGINS), "KULP_TEST_SECONDS": "1"}
    argv = [sys.executable, "-m", "pytest", "-p", "limit_plugin", "-p", "no:cacheprovider", "--junitxml=r.xml", "."]
    subprocess.run(argv, cwd=tmp_path, env=env, capture_output=True, timeout=within)
    return parse_junit((tmp_path / "r.xml").read_text(encoding="utf-8"))


def test_a_hanging_test_fails_and_the_rest_still_run(tmp_path):
    result = run(tmp_path, "def test_hangs():\n    while True:\n        pass\n\ndef test_next():\n    pass\n")
    assert result.failed_ids == ["test_x::test_hangs"] and result.passed == 1
    assert "Kulp stopped this test after 1 seconds" in result.message


def test_code_that_catches_every_exception_is_still_stopped(tmp_path):
    result = run(
        tmp_path,
        "import time\n\ndef test_hangs():\n    while True:\n        try:\n            time.sleep(5)\n"
        "        except Exception:\n            pass\n",
    )
    assert result.failed_ids == ["test_x::test_hangs"]


def test_a_stop_that_the_code_swallows_is_sent_again(tmp_path):
    result = run(
        tmp_path,
        "def test_hangs():\n    swallowed = 0\n    while True:\n        try:\n            while True:\n"
        "                pass\n        except BaseException:\n            swallowed += 1\n"
        "            if swallowed > 1:\n                raise\n",
    )
    assert result.failed_ids == ["test_x::test_hangs"]


def test_stopping_needs_no_call_of_its_own(tmp_path):
    # A runaway recursion that catches its own errors lives at the recursion limit. Here the code
    # spins with room for the handler's own frame and nothing more, so a handler that calls anything
    # raises RecursionError instead, which the code swallows.
    code = """
went_up = False

def dig():
    global went_up
    try:
        dig()
    except RecursionError:
        if not went_up:  # go up one level, leaving room for exactly one frame
            went_up = True
            raise
        while True:
            try:
                while True:
                    pass
            except RecursionError:
                pass

def test_hangs():
    dig()

def test_next():
    pass
"""
    result = run(tmp_path, code, within=30)
    assert result.failed_ids == ["test_x::test_hangs"] and result.passed == 1


@pytest.mark.parametrize("when", ["", "    yield\n"])
def test_a_hanging_fixture_is_stopped_too(tmp_path, when):
    result = run(
        tmp_path,
        "import time\nimport pytest\n\n@pytest.fixture\ndef slow():\n" + when + "    time.sleep(30)\n\n"
        "def test_uses_it(slow):\n    pass\n\ndef test_next():\n    pass\n",
    )
    assert "test_x::test_uses_it" in result.failed_ids and result.passed >= 1


def test_quick_tests_are_left_alone(tmp_path):
    result = run(tmp_path, "def test_a():\n    pass\n\ndef test_b():\n    pass\n")
    assert (result.outcome, result.passed, result.failed_ids) == ("passed", 2, [])

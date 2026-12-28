"""A pytest plugin for the sandbox: fail any one test that runs too long, so the rest still run.

Without it, one hanging test keeps a whole suite run from reporting anything. It is copied into the
container, so it may import only pytest and the standard library, and must run on Python 3.8.
"""

import os
import signal

import pytest

SECONDS = int(os.environ.get("KULP_TEST_SECONDS", "60"))


def _too_slow(signum, frame):
    # pytest.fail raises past `except Exception`, so the code under test cannot swallow it.
    pytest.fail(f"Kulp stopped this test after {SECONDS} seconds", pytrace=False)


def _limited(item):
    signal.signal(signal.SIGALRM, _too_slow)
    # Again every second until the test lets go: code can swallow one stop, and in a runaway
    # recursion the handler often cannot even be called, which looks like any other RecursionError.
    signal.setitimer(signal.ITIMER_REAL, SECONDS, 1)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)


pytest_runtest_setup = pytest_runtest_call = pytest_runtest_teardown = pytest.hookimpl(hookwrapper=True)(_limited)

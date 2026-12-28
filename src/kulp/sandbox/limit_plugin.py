"""A pytest plugin for the sandbox: fail any one test that runs too long, so the rest still run.

Without it, one hanging test keeps a whole suite run from reporting anything. It is copied into the
container, so it may import only pytest and the standard library, and must run on Python 3.8.
"""

import os
import signal

import pytest

SECONDS = int(os.environ.get("KULP_TEST_SECONDS", "60"))


class TooSlow(BaseException):  # not an Exception, so `except Exception` cannot swallow it
    def __str__(self):
        return f"Kulp stopped this test after {SECONDS} seconds"


# Made in advance: in a runaway recursion there may be room for the handler and not one call more.
_STOP = TooSlow()


def _too_slow(signum, frame):
    _STOP.__traceback__ = None  # or each stop would add to the one before
    raise _STOP


def _limited(item):
    signal.signal(signal.SIGALRM, _too_slow)
    # Again and again until the test lets go: code can swallow one stop, and in a runaway recursion
    # the handler often cannot even be called, which looks like any other RecursionError.
    signal.setitimer(signal.ITIMER_REAL, SECONDS, 0.1)
    yield
    signal.setitimer(signal.ITIMER_REAL, 0)


pytest_runtest_setup = pytest_runtest_call = pytest_runtest_teardown = pytest.hookimpl(hookwrapper=True)(_limited)

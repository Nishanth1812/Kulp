"""A pytest plugin for the sandbox: fail any one test that runs too long, so the rest still run.

Without it, one hanging test keeps a whole suite run from reporting anything. It is copied into the
container, so it may import only pytest and the standard library, and must run on Python 3.8.
"""

import os
import signal
import time

import pytest

SECONDS = int(os.environ.get("KULP_TEST_SECONDS", "60"))  # only the tests of this plugin set it


class TooSlow(BaseException):  # not an Exception, so `except Exception` cannot swallow it
    def __str__(self):
        return f"Kulp stopped this test after {SECONDS} seconds"


# Made in advance: in a runaway recursion there may be room for the handler and not one call more.
_STOP = TooSlow()


def _too_slow(signum, frame):
    _STOP.__traceback__ = None  # or each stop would add to the one before
    raise _STOP


def _limited(seconds):
    signal.signal(signal.SIGALRM, _too_slow)
    # Again and again until the code lets go: it can swallow one stop, and in a runaway recursion
    # the handler often cannot even be called, which looks like any other RecursionError.
    signal.setitimer(signal.ITIMER_REAL, seconds, 0.1)
    yield
    # Disarmed between phases, or a stop would land in pytest's own report writing.
    signal.setitimer(signal.ITIMER_REAL, 0)


def _phase(item):
    """Setup, the test and teardown share the one limit."""
    left = getattr(item, "kulp_left", SECONDS)
    began = time.monotonic()
    yield from _limited(max(left, 1))
    item.kulp_left = left - (time.monotonic() - began)


pytest_runtest_setup = pytest_runtest_call = pytest_runtest_teardown = pytest.hookimpl(hookwrapper=True)(_phase)


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):  # importing a test file can hang too
    yield from _limited(SECONDS)

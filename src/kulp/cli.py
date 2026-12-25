"""The `kulp` command."""

import argparse
import re
import sys

from kulp.config import Settings
from kulp.deps import Deps
from kulp.graph import run
from kulp.models import RunState
from kulp.sandbox.client import Sandbox, server_process
from kulp.services.github import fetch_issue, parse_issue_url
from kulp.services.llm import make_llm

CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # all but newline and tab


def _show(text: str, file=None) -> None:
    # Text from the issue and the model ends up here; it must not be able to drive the terminal.
    print(CONTROL.sub("", text), file=file)


def _report(state: RunState) -> int:
    if state.status == "reproduced":
        _show(f"Reproduced: {state.reason}\nCommit: {state.head_sha}\nTest ({state.test.path}):\n\n{state.test.code}")
        return 0
    if state.status == "not_reproduced":
        _show(f"Could not reproduce: {state.reason}")
        return 2
    _show(f"Error: {state.reason}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Exit code: 0 reproduced, 2 not reproduced, 1 error."""
    for stream in (sys.stdout, sys.stderr):  # a redirected Windows console cannot print every character
        stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="kulp", description="Turn a GitHub issue into a failing test.")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("run", help="reproduce the bug in one issue")
    command.add_argument("issue_url")
    command.add_argument("--ref", help="commit to treat as HEAD")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:  # argparse exits with 2, which here means "not reproduced"
        return 1 if stop.code else 0

    try:
        parse_issue_url(args.issue_url)  # a bad address should fail before anything starts
        settings = Settings.from_env()
        with Sandbox(server_process(settings.workdir)) as sandbox:
            state = run(args.issue_url, Deps(make_llm(settings), sandbox, settings, fetch_issue), ref=args.ref)
    except Exception as error:  # last line of defence: one readable line, not a traceback
        _show(f"Error: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return _report(state)

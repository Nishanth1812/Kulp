"""The `kulp` command."""

import argparse
import logging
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


def _show_progress() -> None:
    log = logging.getLogger("kulp")
    log.handlers = [logging.StreamHandler()]  # stderr, so that stdout holds only the answer
    log.setLevel(logging.INFO)


def _report(state: RunState) -> int:
    if state.status in ("culprit_found", "not_sure"):
        found = state.culprit
        answer = f"Culprit: {found.sha[:12]} {found.subject}" if found else f"Not sure: {state.reason}"
        if maybe := state.suspect:
            answer += f"\nSuspect, not confirmed: {maybe.sha[:12]} {maybe.subject}"
        _show(f"{answer}\nCommit: {state.head_sha}\nTest ({state.test.path}):\n\n{state.test.code}")
        return 0 if found else 2
    if state.status == "not_reproduced":
        _show(f"Could not reproduce: {state.reason}")
        return 2
    _show(f"Error: {state.reason}", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Exit code: 0 culprit found, 2 not reproduced or not sure, 1 error."""
    for stream in (sys.stdout, sys.stderr):  # a redirected Windows console cannot print every character
        stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="kulp", description="Find the commit behind a GitHub issue.")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("run", help="reproduce one issue and find what broke it")
    command.add_argument("issue_url")
    command.add_argument("--ref", help="commit to treat as HEAD")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:  # argparse exits with 2, which here means "no answer"
        return 1 if stop.code else 0

    try:
        parse_issue_url(args.issue_url)  # a bad address should fail before anything starts
        settings = Settings.from_env()
        _show_progress()
        with Sandbox(server_process(settings.workdir)) as sandbox:
            state = run(args.issue_url, Deps(make_llm(settings), sandbox, settings, fetch_issue), ref=args.ref)
    except Exception as error:  # last line of defence: one readable line, not a traceback
        _show(f"Error: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    return _report(state)

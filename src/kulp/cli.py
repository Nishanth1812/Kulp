"""The `kulp` command."""

import argparse
import logging
import os
import re
import sys
from contextlib import nullcontext

from kulp.config import Settings
from kulp.deps import Deps
from kulp.graph import open_checkpointer, resume, run
from kulp.models import RunState
from kulp.sandbox.client import Sandbox, server_process
from kulp.services.github import fetch_issue, parse_issue_url
from kulp.services.llm import make_llm
from kulp.services.store import Store

CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")  # all but newline and tab


def _show(text: str, file=None) -> None:
    # Text from the issue and the model ends up here; it must not be able to drive the terminal.
    print(CONTROL.sub("", text), file=file)


def _show_progress() -> None:
    log = logging.getLogger("kulp")
    log.handlers = [logging.StreamHandler()]  # stderr, so that stdout holds only the answer
    log.setLevel(logging.INFO)


def _report(state: RunState) -> int:
    if state.status in ("culprit_found", "not_sure", "awaiting_approval"):
        found = state.culprit
        answer = f"Culprit: {found.sha[:12]} {found.subject}" if found else f"Not sure: {state.reason}"
        if maybe := state.suspect:
            answer += f"\nSuspect, not confirmed: {maybe.sha[:12]} {maybe.subject}"
        _show(f"{answer}\nCommit: {state.head_sha}\nTest ({state.test.path}):\n\n{state.test.code}")
        if state.explanation:
            _show(f"\nWhy: {state.explanation}")
        if state.fix:
            source = "the commit undone" if state.fix.source == "revert" else "written by the model"
            _show(f"\nFix ({source}; {state.suite_note}):\n\n{state.fix.diff}")
        elif state.suite_note:
            _show(f"\n{state.suite_note}")
        if state.status == "awaiting_approval":
            _show(f"\nWaiting for your approval: run {state.run_id}")
        return 0 if found else 2
    if state.status == "not_reproduced":
        _show(f"Could not reproduce: {state.reason}")
        return 2
    _show(f"Error: {state.reason}", file=sys.stderr)
    return 1


def _fail(error: Exception) -> int:
    message = f"Error: {type(error).__name__}: {error}"
    if url := os.environ.get("DATABASE_URL"):  # it holds a password, and errors like to quote it
        message = message.replace(url, "DATABASE_URL")
    _show(message, file=sys.stderr)
    return 1


def _database_url() -> str:
    if url := os.environ.get("DATABASE_URL"):
        return url
    raise ValueError("DATABASE_URL is not set")


def _db_setup() -> int:
    url = _database_url()
    Store(url).create_schema()  # first, because a bad address fails quickly and clearly here
    with open_checkpointer(url) as saver:
        saver.setup()
    _show("The database is ready.")
    return 0


def _resume(run_id: str) -> int:
    url = _database_url()
    _show_progress()
    with open_checkpointer(url) as saver:  # no model and no Docker: what is left needs neither
        state = resume(run_id, Deps(None, None, None, None, store=Store(url)), saver)
    _show(f"Run {run_id}: {state.status} {state.posted_url}".rstrip())
    return 0


def main(argv: list[str] | None = None) -> int:
    """Exit code: 0 culprit found, 2 not reproduced or not sure, 1 error."""
    for stream in (sys.stdout, sys.stderr):  # a redirected Windows console cannot print every character
        stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="kulp", description="Find the commit behind a GitHub issue.")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("run", help="reproduce one issue and find what broke it")
    command.add_argument("issue_url")
    command.add_argument("--ref", help="commit to treat as HEAD")
    commands.add_parser("db-setup", help="create the tables in the database at DATABASE_URL")
    command = commands.add_parser("resume", help="carry on a run that has been approved or rejected")
    command.add_argument("run_id")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:  # argparse exits with 2, which here means "no answer"
        return 1 if stop.code else 0

    try:
        if args.command == "db-setup":
            return _db_setup()
        if args.command == "resume":
            return _resume(args.run_id)
        parse_issue_url(args.issue_url)  # a bad address should fail before anything starts
        settings = Settings.from_env()
        _show_progress()
        url = settings.database_url
        saved = open_checkpointer(url) if url else nullcontext()
        with Sandbox(server_process(settings.workdir)) as sandbox, saved as saver:
            store = Store(url) if url else None
            deps = Deps(make_llm(settings), sandbox, settings, fetch_issue, store=store)
            state = run(args.issue_url, deps, ref=args.ref, checkpointer=saver)
    except Exception as error:  # last line of defence: one readable line, not a traceback
        return _fail(error)
    return _report(state)

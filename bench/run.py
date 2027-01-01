"""Run each system over the benchmark, once per case and model, and score what it produces.

    uv run python -m bench.run kulp bench/results/kulpbench.jsonl --max-cost 0

The model comes from the settings Kulp always reads, so a second model needs no new option. Run `kulp`
first: the two git baselines start from its test and from the release it found the test passing on.
"""

import argparse
import json
import logging
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Literal
from uuid import uuid4

from langfuse import get_client, propagate_attributes
from pydantic import BaseModel

from bench.baselines import bare, llm_rank, plain_bisect
from bench.dataset import Entry, load
from kulp.analysis.bisect import NOT_CHECKED_OUT
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import BugReport, ReproTest, RunState
from kulp.nodes.culprit import find_culprit
from kulp.nodes.intake import intake
from kulp.nodes.reproduce import reproduce
from kulp.sandbox.client import Sandbox, server_process
from kulp.services.github import fetch_issue, parse_issue_url
from kulp.services.gitrepo import commit_date, merge_base
from kulp.services.llm import make_llm

log = logging.getLogger("kulpbench")
System = Literal["kulp", "plain_bisect", "llm_rank", "bare"]
NEED_KULP = ("plain_bisect", "llm_rank")
OUTAGES = 3  # in a row: a spent daily quota would otherwise be tried on every case left


class Result(BaseModel):
    """What one system made of one case with one model."""

    id: str
    system: System
    model: str  # <provider>:<model>
    run_id: str
    fail_to_pass: bool = False  # its test fails before the fix and passes with it
    reproduced: bool  # it claimed a test
    culprit_sha: str | None = None
    reason: str = ""
    infra_error: bool = False  # not an answer: tried again next time
    commits: list[tuple[str, bool, bool]] = []  # hash, installs as of today, installs as of its date
    cost_usd: float | None = None
    test: ReproTest | None = None
    good_sha: str = ""
    at: str = ""  # when, in UTC
    kulp_commit: str = ""
    repeats: int | None = None
    attempts: int | None = None
    context_chars: int | None = None


def _rows(path: Path) -> list[Result]:
    if not path.exists():
        return []
    return [Result.model_validate_json(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def read_results(path: Path) -> list[Result]:
    """The latest row of each case, system and model."""
    return list({(row.id, row.system, row.model): row for row in _rows(path)}.values())


def run_all(
    entries: list[Entry], system: str, model: str, out: Path, max_cost_usd: float, run_one: Callable[[Entry], Result]
) -> None:
    """Add one line to `out` for each case not finished yet, until the money or the service runs out."""
    done = {row.id for row in read_results(out) if (row.system, row.model) == (system, model) and not row.infra_error}
    # shortcut: an attempt that broke down reports no cost, so a paid run can pass the cap by those
    spent = sum(row.cost_usd or 0 for row in _rows(out))
    outages = 0
    for entry in entries:
        if entry.id in done:
            continue
        if spent and spent >= max_cost_usd:
            log.warning("Stopped: $%.2f spent of a cap of $%.2f", spent, max_cost_usd)
            return
        log.info("%s on %s with %s", system, entry.id, model)
        try:
            row = run_one(entry)
        except Exception as error:  # an outage or a rate limit, not a verdict
            reason = f"{type(error).__name__}: {error}"[:600]
            row = Result(id=entry.id, system=system, model=model, run_id="", reproduced=False,
                         infra_error=True, reason=reason)  # fmt: skip
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8", newline="\n") as file:
            file.write(row.model_dump_json() + "\n")
        log.info("  fail-to-pass %s, culprit %s %s", row.fail_to_pass, row.culprit_sha, row.reason[:200])
        spent += row.cost_usd or 0
        if row.cost_usd is None and not row.infra_error:
            log.warning("Stopped: the cost of that run is unknown, so the cap cannot be checked")
            return
        outages = outages + 1 if row.infra_error else 0
        if outages == OUTAGES:
            log.warning("Stopped: %d cases in a row broke down", OUTAGES)
            return


def _outcomes(entry: Entry, sha: str, test: ReproTest, deps: Deps) -> set[str]:
    """How the test ends at `sha`, installed as of that day. Empty if it does not install."""
    workspace = deps.sandbox.checkout(entry.issue_url.rsplit("/issues/", 1)[0], sha)
    try:
        if not deps.sandbox.install(workspace.id, commit_date(workspace.path, workspace.commit)).ok:
            return set()
        runs = range(deps.settings.repeats)
        return {deps.sandbox.run_test(workspace.id, test.path, test.code).outcome for _ in runs}
    finally:
        deps.sandbox.remove(workspace.id)


def fail_to_pass(entry: Entry, test: ReproTest, deps: Deps) -> bool:
    """The only proof of a reproduction that is accepted: every system is scored the same way."""
    if _outcomes(entry, entry.head_sha, test, deps) != {"failed"}:
        return False
    return _outcomes(entry, entry.fix_sha, test, deps) == {"passed"}


class _Watched:
    """A sandbox that notes which commits installed as of their date, and leaves nothing behind."""

    def __init__(self, sandbox):
        self.sandbox, self.commits, self.open, self.dated = sandbox, {}, set(), {}

    def checkout(self, repo_url: str, commit: str):
        workspace = self.sandbox.checkout(repo_url, commit)
        self.commits[workspace.id] = workspace.commit
        self.open.add(workspace.id)
        return workspace

    def install(self, workspace_id: str, cap_date: str | None = None):
        installed = self.sandbox.install(workspace_id, cap_date)
        if cap_date and workspace_id in self.commits:
            self.dated[self.commits[workspace_id]] = installed.ok
        return installed

    def run_test(self, *args, **kwargs):
        return self.sandbox.run_test(*args, **kwargs)

    def remove(self, workspace_id: str) -> None:
        self.sandbox.remove(workspace_id)
        self.open.discard(workspace_id)

    def tidy(self) -> None:
        for workspace_id in list(self.open):
            with suppress(Exception):  # failing to tidy must not replace the answer or the real error
                self.remove(workspace_id)


def _plain_installs(state: RunState, dated: dict, sandbox, known: dict) -> list[tuple[str, bool, bool]]:
    """Whether each commit Kulp dated would also have installed with today's packages."""
    found = []
    for sha, dated_ok in dated.items():
        if merge_base(state.repo_dir, sha, state.head_sha) != sha:
            continue  # the commit made to undo the suspect, not one from the project's history
        if sha not in known:
            workspace = sandbox.checkout(state.repo_dir, sha)
            try:
                known[sha] = sandbox.install(workspace.id).ok
            finally:
                sandbox.remove(workspace.id)
        found.append((sha, known[sha], dated_ok))
    return found


def _kulp(entry: Entry, deps: Deps, run_id: str, earlier: list[Result]) -> dict:
    """Kulp's first three steps, as a run would take them. Writing a fix is not measured."""
    sandbox = _Watched(deps.sandbox)
    watched = replace(deps, sandbox=sandbox, fetch_issue=partial(deps.fetch_issue, as_of=entry.as_of))
    try:
        state = RunState(run_id=run_id, issue_url=entry.issue_url, ref=entry.head_sha)
        state = state.model_copy(update=intake(state, watched))
        state = state.model_copy(update=reproduce(state, watched))
        if state.status == "reproduced":
            state = state.model_copy(update=find_culprit(state, watched))
        if "the search failed:" in state.reason or NOT_CHECKED_OUT in state.reason:
            raise RuntimeError(state.reason)
        known = {sha: plain for row in earlier if row.id == entry.id for sha, plain, _ in row.commits}
        commits = _plain_installs(state, sandbox.dated, deps.sandbox, known)
    finally:
        sandbox.tidy()
    return {
        "reproduced": state.test is not None,
        "fail_to_pass": bool(state.test) and fail_to_pass(entry, state.test, deps),
        "culprit_sha": state.culprit.sha if state.culprit else None,
        "reason": state.reason,
        "test": state.test,
        "good_sha": state.good_sha,
        "commits": commits,
    }


def _as_written(entry: Entry, deps: Deps) -> BugReport:
    """The issue's own words, with no model reading it first."""
    owner, repo, number = parse_issue_url(entry.issue_url)
    issue = deps.fetch_issue(owner, repo, number, deps.settings.github_token, as_of=entry.as_of)
    return BugReport(repo=f"{owner}/{repo}", issue_number=number, title=issue["title"], body=issue["body"],
                     summary=issue["title"], expected="", actual="")  # fmt: skip


def _baseline(system: str, entry: Entry, deps: Deps, model: str, earlier: list[Result]) -> dict:
    if system == "bare":
        test = bare(entry, _as_written(entry, deps), deps)
        score = bool(test) and fail_to_pass(entry, test, deps)
        return {"reproduced": bool(test), "fail_to_pass": score, "test": test}
    kulp = next(row for row in earlier if (row.id, row.system, row.model) == (entry.id, "kulp", model))
    nothing = {"reproduced": False}
    if system == "plain_bisect" and not kulp.test:
        return {**nothing, "reason": "no test: Kulp wrote none for this case"}
    if not kulp.good_sha:
        return {**nothing, "reason": "no good point: Kulp found no release where its test passes"}
    if system == "plain_bisect":
        culprit = plain_bisect(entry, kulp.test, kulp.good_sha, deps)
    else:
        culprit = llm_rank(entry, _as_written(entry, deps), kulp.good_sha, deps)
    reason = "" if culprit else "named no commit"
    return {**nothing, "culprit_sha": culprit, "good_sha": kulp.good_sha, "reason": reason}


def cost_of(run_id: str, model: str, client=None, wait: Callable = time.sleep) -> float | None:
    """What Langfuse says a run cost. None if it cannot say."""
    if model.endswith(":free"):
        return 0.0
    client = client or get_client()
    client.flush()
    last = None
    for _ in range(20):  # it takes a while to arrive: ask until two answers in a row agree
        wait(30)
        count, total, cursor = 0, 0.0, None
        while True:
            page = client.api.observations.get_many(session_id=run_id, fields="core,usage", cursor=cursor)
            count += len(page.data)
            total += sum(one.total_cost or 0 for one in page.data)
            if not (cursor := page.meta.cursor):
                break
        if count and (count, total) == last:
            return total
        last = (count, total)
    return None


def docker_alive() -> bool:
    try:
        return subprocess.run(["docker", "version"], capture_output=True, timeout=60).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def cached_fetch(path: Path, fetch: Callable = fetch_issue) -> Callable:
    """Read each issue once: every system then sees the same words, and GitHub is asked far less."""

    def fetch_once(owner: str, repo: str, number: int, token: str | None = None, as_of: str | None = None) -> dict:
        key = f"{owner}/{repo}#{number}@{as_of}"
        known = json.loads(path.read_text("utf-8")) if path.exists() else {}
        if key not in known:
            known[key] = fetch(owner, repo, number, token, as_of=as_of)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(known), encoding="utf-8")
        return known[key]

    return fetch_once


def _kulp_commit() -> str:
    """The commit of Kulp that is running, or "" outside a git checkout."""
    argv = ["git", "-C", str(Path(__file__).parents[1]), "rev-parse", "HEAD"]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def runner(system: str, model: str, deps: Deps, out: Path, alive: Callable = docker_alive) -> Callable:
    """`run_one(entry)` for one system."""

    def run_one(entry: Entry) -> Result:
        run_id = uuid4().hex
        with propagate_attributes(session_id=run_id):  # so that Langfuse can add up what it cost
            if system == "kulp":
                found = _kulp(entry, deps, run_id, read_results(out))
            else:
                found = _baseline(system, entry, deps, model, read_results(out))
        if not (found.get("fail_to_pass") or found.get("culprit_sha")) and not alive():
            raise RuntimeError("Docker stopped answering")  # a failure then says nothing about the system
        cost = cost_of(run_id, model)
        used = deps.settings
        return Result(id=entry.id, system=system, model=model, run_id=run_id, cost_usd=cost,
                      at=datetime.now(UTC).isoformat(timespec="seconds"), kulp_commit=_kulp_commit(),
                      repeats=used.repeats, attempts=used.attempts, context_chars=used.context_chars,
                      **found)  # fmt: skip

    return run_one


def ready(entries: list[Entry], system: str, model: str, rows: list[Result]) -> list[Entry]:
    """The cases `system` can be run on now."""
    if system not in NEED_KULP:
        return entries
    answered = {row.id for row in rows if (row.system, row.model) == ("kulp", model) and not row.infra_error}
    return [entry for entry in entries if entry.id in answered]


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bench.run")
    parser.add_argument("system", choices=["kulp", "plain_bisect", "llm_rank", "bare"])
    parser.add_argument("out", type=Path)
    parser.add_argument("--max-cost", type=float, required=True, help="stop once this many dollars are spent")
    parser.add_argument("--entries", type=Path, default=Path(__file__).with_name("kulpbench.jsonl"))
    parser.add_argument("--unverified", action="store_true", help="also run cases nobody has checked: a trial")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings.from_env()
    model = f"{settings.provider}:{settings.model}"
    entries = ready(load(args.entries, args.unverified), args.system, model, read_results(args.out))
    log.info("%d cases for %s", len(entries), args.system)
    with Sandbox(server_process(settings.workdir)) as sandbox:
        deps = Deps(make_llm(settings), sandbox, settings, cached_fetch(args.out.with_suffix(".issues.json")))
        run_all(entries, args.system, model, args.out, args.max_cost, runner(args.system, model, deps, args.out))


if __name__ == "__main__":
    main()

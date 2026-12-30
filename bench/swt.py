"""Kulp's tests for SWT-bench, a public set of bugs, in the form its harness reads.

    uv run python -m bench.swt bench/results/swt-predictions.jsonl --limit 3

The harness (logic-star-ai/swt-bench) does the scoring. Only free models: nothing here caps a cost.
"""

import argparse
import json
import logging
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from bench.run import _Watched, docker_alive
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import ReproTest, RunState
from kulp.nodes.intake import intake
from kulp.nodes.reproduce import reproduce
from kulp.sandbox.client import Sandbox, server_process
from kulp.services.llm import make_llm

log = logging.getLogger("kulpbench")
ROWS = (
    "https://datasets-server.huggingface.co/rows"
    "?dataset=princeton-nlp%2FSWE-bench_Lite&config=default&split=test&offset={}&length=100"
)
# The projects of SWE-bench Lite whose tests run under pytest. Django and SymPy use their own runners.
PYTEST_REPOS = frozenset(
    {
        "astropy/astropy", "matplotlib/matplotlib", "mwaskom/seaborn", "pallets/flask", "psf/requests",
        "pydata/xarray", "pylint-dev/pylint", "pytest-dev/pytest", "scikit-learn/scikit-learn", "sphinx-doc/sphinx",
    }  # fmt: skip
)


def _patch(test: ReproTest) -> str:
    """A git patch that adds the test as a new file."""
    lines = test.code.removesuffix("\n").split("\n")
    added = "".join(f"+{line}\n" for line in lines)
    return (
        f"diff --git a/{test.path} b/{test.path}\nnew file mode 100644\n--- /dev/null\n+++ b/{test.path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n{added}"
    )


def predictions(rows: list[dict], run_one: Callable[[dict], ReproTest | None], model: str) -> list[dict]:
    """One line per pytest instance. An outage gives no line, so that it is tried again."""
    found = []
    for row in rows:
        if row["repo"] not in PYTEST_REPOS:
            continue
        try:
            test = run_one(row)
        except Exception as error:
            log.warning("  %s not settled: %s: %s", row["instance_id"], type(error).__name__, error)
            continue
        patch = _patch(test) if test else ""
        found.append({"instance_id": row["instance_id"], "model_name_or_path": model, "model_patch": patch})
    return found


def write_test(row: dict, deps: Deps, alive: Callable = docker_alive) -> ReproTest | None:
    """Kulp's test for one instance: its first two steps, on the issue text the dataset gives."""
    title, _, body = row["problem_statement"].strip().partition("\n")
    issue = {"title": title, "body": body.strip(), "comments": []}
    number = int(row["instance_id"].rsplit("-", 1)[1])
    sandbox = _Watched(deps.sandbox)
    given = replace(deps, sandbox=sandbox, fetch_issue=lambda *args, **kwargs: issue)
    try:
        url = f"https://github.com/{row['repo']}/issues/{number}"
        state = RunState(run_id=uuid4().hex, issue_url=url, ref=row["base_commit"])
        state = state.model_copy(update=intake(state, given))
        state = state.model_copy(update=reproduce(state, given))
    finally:
        sandbox.tidy()
    if not state.test and not alive():
        raise RuntimeError("Docker stopped answering")
    return state.test


def _dataset() -> list[dict]:
    rows = []
    while True:
        with urllib.request.urlopen(ROWS.format(len(rows)), timeout=60) as response:
            page = json.load(response)
        rows += [one["row"] for one in page["rows"]]
        if not page["rows"] or len(rows) >= page["num_rows_total"]:
            return rows


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="bench.swt")
    parser.add_argument("out", type=Path)
    parser.add_argument("--limit", type=int, help="stop after this many new instances")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = Settings.from_env()
    if not settings.model.endswith(":free"):
        raise SystemExit("only free models: nothing here caps what a run costs")
    model = f"{settings.provider}:{settings.model}"
    lines = args.out.read_text("utf-8").splitlines() if args.out.exists() else []
    done = {row["instance_id"] for row in map(json.loads, lines) if row["model_name_or_path"] == model}
    waiting = [row for row in _dataset() if row["repo"] in PYTEST_REPOS and row["instance_id"] not in done]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with Sandbox(server_process(settings.workdir)) as sandbox:
        deps = Deps(make_llm(settings), sandbox, settings, fetch_issue=None)
        for row in waiting[: args.limit]:
            log.info(row["instance_id"])
            for found in predictions([row], lambda one: write_test(one, deps), model):
                with args.out.open("a", encoding="utf-8", newline="\n") as file:  # one at a time: a stop loses nothing
                    file.write(json.dumps(found) + "\n")


if __name__ == "__main__":
    main()

"""Gather benchmark cases from merged fixes. No model is asked.

    GITHUB_TOKEN=... uv run python -m bench.collect find <out.jsonl> <owner/repo> ...
    uv run python -m bench.collect build <candidates.jsonl> bench/kulpbench.jsonl

`find` only reads GitHub. `build` runs the tests, so it needs Docker, and no token. Both add to their
output, and `build` leaves out what it has already kept or refused.
"""

import ast
import json
import logging
import os
import re
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

from bench.dataset import Entry, build_entry
from kulp.analysis.bisect import make_evaluator
from kulp.config import Settings
from kulp.deps import Deps
from kulp.models import ReproTest, RunResult, RunState
from kulp.sandbox.client import Sandbox, server_process
from kulp.services.github import _get_json, fetch_issue
from kulp.services.gitrepo import commit_date, full_sha, read_file

log = logging.getLogger("kulpbench")
ROOT = Path(__file__).parents[1]
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
PAGES = 3  # of 100 merged fixes each, newest first
MAX_TESTS = 4  # of one fix; each can cost a whole search
# What a reporter writes about something that used to work. A "regression test" says nothing of the kind.
SAYS_IT_WORKED = re.compile(
    r"regress(?:ed|es|ion(?![ -](?:test|coverage|subtest|case)))|used to|no longer|stopped working"
    r"|broken? (?:in|since|by|after)|worked (?:fine |correctly )?(?:in|on|before|with|until)"
    r"|since (?:version |v)?\d|after (?:upgrad|updat)",
    re.IGNORECASE,
)


def _is_test(node: ast.stmt) -> bool:
    return isinstance(node, FUNCTIONS) and node.name.startswith("test")


def _tests(code: str) -> dict[str, str]:
    """Each test in a file, "test_a" or "SomeClass::test_c", with its syntax tree as text."""
    found = {}
    for node in ast.parse(code).body:
        if _is_test(node):
            found[node.name] = ast.dump(node)
        elif isinstance(node, ast.ClassDef):  # unittest classes are called anything
            found.update({f"{node.name}::{one.name}": ast.dump(one) for one in node.body if _is_test(one)})
    return found


def touched_tests(before: str | None, after: str | None) -> list[str]:
    """The tests that are new or different in `after`."""
    try:
        old, new = _tests(before or ""), _tests(after or "")
    except SyntaxError:
        return []
    return [name for name, tree in new.items() if old.get(name) != tree]


def _drop_unused_imports(tree: ast.Module) -> None:
    """An import that only a removed test needed can fail on older code, and take the whole file with it."""
    # shortcut: by name only, so a fixture imported to apply itself is lost; the fix's test then fails to confirm
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used.add(node.id)
        elif isinstance(node, ast.arg):  # a fixture is asked for by argument name
            used.add(node.arg)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):  # usefixtures, "Type" hints
            used.add(node.value)
    body = []
    for node in tree.body:
        if isinstance(node, ast.Import | ast.ImportFrom) and getattr(node, "module", None) != "__future__":
            node.names = [
                one for one in node.names if one.name == "*" or (one.asname or one.name.split(".")[0]) in used
            ]
            if not node.names:
                continue
        body.append(node)
    tree.body = body


def only_tests(code: str, keep: list[str]) -> str:
    """`code` without its other tests, which may use things older commits do not have."""

    def wanted(node: ast.stmt, prefix: str = "") -> bool:
        return not _is_test(node) or prefix + node.name in keep

    tree = ast.parse(code)
    tree.body = [node for node in tree.body if wanted(node)]
    for node in tree.body:
        if isinstance(node, ast.ClassDef):  # never removed: another class may be built on it
            node.body = [one for one in node.body if wanted(one, f"{node.name}::")] or [ast.Pass()]
    _drop_unused_imports(tree)
    return ast.unparse(tree) + "\n"


def linked_issue(body: str | None, repo: str) -> int | None:
    """The issue of `repo` that a pull request says it closes."""
    name = re.escape(repo)
    words = r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?\s+"
    found = re.search(
        rf"{words}(?:https://github\.com/{name}/issues/|{name}#|#)(\d+)", body or "", re.IGNORECASE
    )
    return int(found[1]) if found else None


def tuning_issues(evals: Path = ROOT / "evals") -> set[str]:
    """Issues Kulp was tuned on: they must not be in the benchmark."""
    address = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/issues/\d+")
    return {url for file in evals.glob("*") if file.is_file() for url in address.findall(file.read_text("utf-8"))}


def _candidate(repo: str, item: dict, token: str | None, get: Callable, skip: set[str]) -> dict | None:
    """One merged pull request from the search, if it fixes a regression and touches a test."""
    owner, name = repo.split("/")
    issue = linked_issue(item["body"], repo)
    url = f"https://github.com/{repo}/issues/{issue}"
    if not issue or url in skip:
        return None
    try:
        read = fetch_issue(owner, name, issue, token, as_of=item["created_at"], get=get)
    except (ValueError, RuntimeError) as error:  # a pull request's number, or an issue since removed
        if isinstance(error, RuntimeError) and not re.search(r"HTTP Error (404|410)\b", str(error)):
            raise  # such as the rate limit: going on would lose candidates without saying so
        log.info("  #%s left out: %s", issue, error)
        return None
    text = "\n\n".join([read["title"], read["body"], *read["comments"]])
    if not SAYS_IT_WORKED.search(text):
        return None
    number = item["number"]
    files = [file["filename"] for file in get(f"/repos/{repo}/pulls/{number}/files", token)]
    python = [file for file in files if file.endswith(".py")]
    tests = [file for file in python if "test" in file]
    if not tests or len(tests) == len(python):  # no test, or nothing but tests changed
        return None
    sha = get(f"/repos/{repo}/pulls/{number}", token)["merge_commit_sha"]
    if not sha:
        return None
    return {
        "id": f"{owner}-{name}-{issue}",
        "issue_url": url,
        "fix_sha": sha,
        "fix_pr": number,
        "as_of": item["created_at"],
        "test_files": tests,
        "issue_text": text,
    }


def find(repo: str, token: str | None, get: Callable = _get_json, skip: set[str] = frozenset()) -> list[dict]:
    """Merged fixes of `repo` for something that used to work."""
    found = []
    for page in range(1, PAGES + 1):
        query = f"repo:{repo}+is:pr+is:merged+linked:issue&sort=created&order=desc&page={page}"
        items = get(f"/search/issues?q={query}", token)["items"]
        found += [one for item in items if (one := _candidate(repo, item, token, get, skip))]
        if len(items) < 100:
            break
    return found


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()] if path.exists() else []


def _add(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as file:
        file.write(line + "\n")


def _case(candidate: dict, repo_dir: str, evaluate_factory: Callable) -> Entry | str:
    try:
        fix = full_sha(repo_dir, candidate["fix_sha"])
        head = full_sha(repo_dir, f"{fix}^1")
    except RuntimeError:
        return "the fix's commit could not be read"
    for path in candidate["test_files"]:
        after = read_file(repo_dir, fix, path)
        if names := touched_tests(read_file(repo_dir, head, path), after):
            break
    else:
        return "no test was added or changed"
    # One file only: the sandbox writes the test beside the original, under its own name.
    test_path = str(PurePosixPath(path).parent / "test_kulp_bench.py")
    refusals, suspected = [], None
    # Each alone: a fix often adds a test for something that never worked beside the one for what broke.
    for one in names[:MAX_TESTS]:
        test = {"path": test_path, "code": only_tests(after, [one])}
        built = build_entry({**candidate, "repo_dir": repo_dir, "head_sha": head, "fix_sha": fix, "test": test},
                            evaluate_factory)  # fmt: skip
        if isinstance(built, Entry):
            if built.confirmed:
                return built
            suspected = suspected or built  # another test may still give a confirmed one
        else:
            log.info("  %s: %s", one, built)
            refusals.append(f"{one}: {built}")
    return suspected or "; ".join(refusals)


def build(candidates: Path, out: Path, clone: Callable, evaluate_factory: Callable) -> None:
    """Keep or refuse each candidate not settled yet. `clone(url)` gives a full checkout's folder."""
    rejected = out.with_suffix(".rejected.jsonl")
    settled = {row["id"] for row in [*_lines(out), *_lines(rejected)]}
    for candidate in _lines(candidates):
        if candidate["id"] in settled:
            continue
        settled.add(candidate["id"])
        log.info("Case %s (fix #%s)", candidate["id"], candidate["fix_pr"])
        try:
            with clone(candidate["issue_url"].rsplit("/issues/", 1)[0]) as repo_dir:
                built = _case(candidate, repo_dir, evaluate_factory)
        except Exception as error:  # an outage, not a verdict on the case: it is tried again next time
            log.warning("  not settled: %s: %s", type(error).__name__, error)
            continue
        if isinstance(built, Entry):
            _add(out, built.model_dump_json())
            log.info("  kept%s", "" if built.confirmed else ", though undoing the suspect did not confirm it")
        else:
            row = {name: candidate[name] for name in ("id", "issue_url", "fix_sha", "fix_pr", "as_of")}
            _add(rejected, json.dumps({**row, "reason": built}))
            log.info("  refused: %s", built)


def sandbox_factory(deps: Deps) -> Callable:
    """The evaluator Kulp itself uses, for the fix's test instead of Kulp's."""

    def factory(case: dict) -> Callable:
        repo_dir, head, test = case["repo_dir"], case["head_sha"], ReproTest(**case["test"])
        # How the test fails before the fix is what "bad" means at older commits.
        workspace = deps.sandbox.checkout(repo_dir, head)
        try:
            installed = deps.sandbox.install(workspace.id, commit_date(repo_dir, head))
            if installed.ok:
                head_run = deps.sandbox.run_test(workspace.id, test.path, test.code)
            else:
                head_run = RunResult(outcome="error", log_tail=installed.log_tail)
        finally:
            deps.sandbox.remove(workspace.id)
        state = RunState(
            run_id=case["id"], issue_url=case["issue_url"], repo_dir=repo_dir, head_sha=head,
            test=test, head_run=head_run,
        )  # fmt: skip
        skips: list[str] = []
        evaluate = make_evaluator(deps, state, skips)

        def explained(sha: str, cap_date: str | None = None) -> str:
            before = len(skips)
            verdict = evaluate(sha, cap_date)
            for why in skips[before:]:  # a refused case is only understood with these
                log.info("    %s", " ".join(why.split())[:300])
            return verdict

        return explained

    return factory


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    match argv:
        case ["find", out, *repos] if repos:
            token, skip = os.environ.get("GITHUB_TOKEN"), tuning_issues()
            seen = {row["id"] for row in _lines(Path(out))}
            for repo in repos:
                found = [one for one in find(repo, token, skip=skip) if one["id"] not in seen]
                for one in found:
                    seen.add(one["id"])
                    _add(Path(out), json.dumps(one))
                log.info("%s: %d new candidates", repo, len(found))
        case ["build", candidates, out]:
            settings = Settings(provider="groq", model="none", llm_api_key="unused")
            with Sandbox(server_process(settings.workdir)) as sandbox:

                @contextmanager
                def clone(url: str):
                    workspace = sandbox.checkout(url, "HEAD")
                    try:
                        yield workspace.path
                    finally:
                        sandbox.remove(workspace.id)

                # No model: nothing here may ask one.
                deps = Deps(llm=None, sandbox=sandbox, settings=settings, fetch_issue=fetch_issue)
                build(Path(candidates), Path(out), clone, sandbox_factory(deps))
        case _:
            raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

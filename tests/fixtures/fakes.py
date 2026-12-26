"""Stand-ins shared by the tests."""

import subprocess
from pathlib import Path

from kulp.models import BugReport, InstallResult, RunResult, Workspace


class FakeLLM:
    """Answers with the given replies in order and remembers what it was asked."""

    def __init__(self, replies: list[str]):
        self.replies, self.calls, self.prompts = list(replies), 0, []

    def complete(self, system: str, user: str, name: str, temperature: float = 0.0) -> str:
        self.calls += 1
        self.prompts.append(user)
        return self.replies.pop(0)


def write_files(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def git(root: Path, *args: str) -> str:
    settings = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false"]
    done = subprocess.run(["git", "-C", str(root), *settings, *args], check=True, capture_output=True, text=True)
    return done.stdout.strip()


def make_repo(root: Path, commits: list[dict[str, str]]) -> tuple[Path, list[str]]:
    """A real git repository with one commit per dictionary of files."""
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init")
    shas = []
    for files in commits:
        write_files(root, files)
        git(root, "add", "-A")
        git(root, "commit", "--allow-empty", "-m", "c")
        shas.append(git(root, "rev-parse", "HEAD"))
    return root, shas


def bug_report(**fields) -> BugReport:
    empty = {"repo": "a/b", "issue_number": 1, "title": "t", "body": "", "summary": "", "expected": "", "actual": ""}
    return BugReport(**{**empty, **fields})


class FakeSandbox:
    """Hands back the given run results in order; the last one repeats."""

    def __init__(self, runs: list[RunResult] = (), workspace_path: str = "ws/w1", installs: bool = True):
        self.runs, self.workspace_path, self.installs = list(runs), workspace_path, installs
        self.run_count, self.codes, self.paths, self.checkouts, self.cap_dates = 0, [], [], [], []
        self.removed = []

    def remove(self, workspace_id: str) -> None:
        self.removed.append(workspace_id)

    def checkout(self, repo_url: str, commit: str) -> Workspace:
        self.checkouts.append((repo_url, commit))
        return Workspace(id="w1", path=self.workspace_path, commit="abc123")

    def install(self, workspace_id: str, cap_date: str | None = None) -> InstallResult:
        self.cap_dates.append(cap_date)
        return InstallResult(ok=self.installs, log_tail="" if self.installs else "no matching distribution")

    def run_test(self, workspace_id: str, path: str, code: str | None = None, timeout_s: int = 300) -> RunResult:
        self.run_count += 1
        self.codes.append(code)
        self.paths.append((workspace_id, path))
        return self.runs.pop(0) if len(self.runs) > 1 else self.runs[0]

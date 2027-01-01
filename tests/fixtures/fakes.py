"""Stand-ins shared by the tests."""

import subprocess
import threading
from copy import deepcopy
from pathlib import Path

from kulp.models import BugReport, Decision, InstallResult, RunResult, Workspace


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


class MemoryStore:
    """The run table, in memory, with the same rules as the real one."""

    def __init__(self):
        self.rows: dict[str, dict] = {}
        self._posting = threading.Lock()
        self.sign_ins: dict[str, int] = {}

    def sign_in_tries(self, address: str) -> int:
        self.sign_ins[address] = self.sign_ins.get(address, 0) + 1
        return self.sign_ins[address]

    def forget_sign_ins(self, address: str) -> None:
        self.sign_ins.pop(address, None)

    def only_one(self, run_id: str):
        return self._posting

    def create_schema(self) -> None:
        pass

    def publish(self, run_id: str, payload: dict) -> None:
        row = {"id": run_id, "status": "awaiting_approval", "payload": deepcopy(payload), "decision": None, "url": ""}
        self.rows.setdefault(run_id, row)

    def get(self, run_id: str) -> dict | None:
        return deepcopy(self.rows.get(run_id))

    def _waiting(self, run_id: str) -> dict | None:
        row = self.rows.get(run_id)
        return row if row and row["status"] == "awaiting_approval" else None

    def waiting(self) -> list[dict]:
        return [
            {"id": run_id, **{name: row["payload"].get(name) for name in ("repo", "issue_number", "title")}}
            for run_id, row in self.rows.items()
            if row["status"] == "awaiting_approval"
        ]

    def save_comment(self, run_id: str, comment: str) -> bool:
        if not (row := self._waiting(run_id)):
            return False
        row["payload"]["comment"] = comment
        return True

    def decide(self, run_id: str, decision: Decision) -> bool:
        if not (row := self._waiting(run_id)):
            return False
        row["status"] = "approved" if decision.action == "approve" else "rejected"
        row["decision"] = decision.model_dump()
        return True

    def reopen(self, run_id: str, problem: str = "") -> None:
        if (row := self.rows.get(run_id)) and row["status"] == "approved":
            row.update(status="awaiting_approval", decision=None)
            row["payload"]["problem"] = problem

    def mark(self, run_id: str, status: str, url: str = "") -> bool:
        if not (row := self.rows.get(run_id)):
            return False
        if status == "posted" and row["status"] != "approved":
            return False
        row.update(status=status, url=url)
        return True


class RepoSandbox:
    """A sandbox over a real repository: the test fails wherever state.txt says "broken"."""

    def __init__(self, repo: Path, fail: str = "AssertionError", installs=lambda sha, dated: True, message: str = ""):
        self.repo, self.fail, self.installs, self.message = Path(repo), fail, installs, message
        self.commits: dict[str, str] = {}
        self.cap_dates, self.codes, self.removed = [], [], []

    def checkout(self, repo_url: str, commit: str) -> Workspace:
        sha = git(self.repo, "rev-parse", f"{commit}^{{commit}}")
        workspace_id = f"w{len(self.commits)}"
        self.commits[workspace_id] = sha
        self.commits.setdefault(self.repo.name, sha)  # the steps name the first checkout by its folder
        return Workspace(id=workspace_id, path=str(self.repo), commit=sha)

    def install(self, workspace_id: str, cap_date: str | None = None) -> InstallResult:
        self.cap_dates.append(cap_date)
        return InstallResult(ok=self.installs(self.commits[workspace_id], cap_date is not None))

    def run_test(self, workspace_id: str, path: str, code: str | None = None, timeout_s: int = 300) -> RunResult:
        self.codes.append(code)
        broken = git(self.repo, "show", f"{self.commits[workspace_id]}:state.txt") == "broken"
        if not broken:
            return RunResult(outcome="passed")
        return RunResult(outcome="failed", exception_type=self.fail, message=self.message)

    def remove(self, workspace_id: str) -> None:
        self.removed.append(workspace_id)

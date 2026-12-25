"""Stand-ins shared by the tests."""

import subprocess
from pathlib import Path

from kulp.models import BugReport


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


def make_repo(root: Path, commits: list[dict[str, str]]) -> tuple[Path, list[str]]:
    """A real git repository with one commit per dictionary of files."""

    def git(*args):
        settings = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false"]
        done = subprocess.run(["git", "-C", str(root), *settings, *args], check=True, capture_output=True, text=True)
        return done.stdout.strip()

    root.mkdir(parents=True, exist_ok=True)
    git("init")
    shas = []
    for files in commits:
        write_files(root, files)
        git("add", "-A")
        git("commit", "--allow-empty", "-m", "c")
        shas.append(git("rev-parse", "HEAD"))
    return root, shas


def bug_report(**fields) -> BugReport:
    empty = {"repo": "a/b", "issue_number": 1, "title": "t", "body": "", "summary": "", "expected": "", "actual": ""}
    return BugReport(**{**empty, **fields})

"""The data that moves through a run."""

from typing import Literal

from pydantic import BaseModel

Status = Literal[
    "running",
    "not_reproduced",
    "reproduced",
    "not_sure",
    "culprit_found",
    "awaiting_approval",
    "approved",
    "rejected",
    "posted",
    "failed",
]


class BugReport(BaseModel):
    """What the issue says, turned into fields."""

    repo: str
    issue_number: int
    title: str
    body: str
    summary: str
    expected: str
    actual: str
    exception_type: str | None = None
    worked_in: str | None = None  # a version the reporter says did not have the bug
    error_message: str | None = None
    snippets: list[str] = []  # Python code blocks found in the issue


class RunResult(BaseModel):
    """What happened when a test ran in the sandbox."""

    outcome: Literal["passed", "failed", "error", "timeout"]  # "error" means it never really ran
    exception_type: str | None = None
    message: str = ""
    log_tail: str = ""
    failed_ids: list[str] = []


class InstallResult(BaseModel):
    ok: bool
    cache_key: str | None = None
    log_tail: str = ""


class Workspace(BaseModel):
    """One checkout of the target repository."""

    id: str
    path: str
    commit: str


class ReproTest(BaseModel):
    path: str
    code: str


class Culprit(BaseModel):
    """The commit that broke it."""

    sha: str
    subject: str
    diff: str


class RunState(BaseModel):
    """Everything known about one run. Each step reads it and fills in more."""

    run_id: str
    issue_url: str
    ref: str | None = None  # commit to treat as HEAD
    repo_url: str = ""
    repo_dir: str = ""
    head_sha: str = ""
    status: Status = "running"
    reason: str = ""
    report: BugReport | None = None
    test: ReproTest | None = None
    head_run: RunResult | None = None
    candidates: list[ReproTest] = []  # accepted tests, strongest evidence first
    candidate_runs: list[RunResult] = []  # how each of them failed on HEAD
    doubted: bool = False  # the tests also fail on the release the reporter says works
    good_sha: str = ""  # a commit where the test passes
    culprit: Culprit | None = None
    suspect: Culprit | None = None  # found by the search but not confirmed

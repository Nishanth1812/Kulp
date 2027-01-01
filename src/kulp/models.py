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
    error_from_comment: bool = False  # the traceback is not the reporter's own
    snippets: list[str] = []  # Python code blocks found in the issue


class RunResult(BaseModel):
    """What happened when a test ran in the sandbox."""

    outcome: Literal["passed", "failed", "error", "timeout"]  # "error" means it never really ran
    exception_type: str | None = None
    message: str = ""
    log_tail: str = ""
    failed_ids: list[str] = []
    passed: int = 0  # how many tests passed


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


class Tried(BaseModel):
    """One commit the search ran the test on."""

    sha: str
    subject: str = ""
    verdict: Literal["good", "bad", "skip"]
    back: int  # how many commits before HEAD
    order: int  # when it was tested, from 0


class Fix(BaseModel):
    """A change that was run and made the test pass."""

    files: dict[str, str]  # path -> the whole new text
    diff: str
    source: Literal["model", "revert"]


# Less than GitHub's 65,536, to leave room for what posting adds.
COMMENT_LIMIT = 60_000


class Decision(BaseModel):
    """What the maintainer chose on the review page."""

    action: Literal["approve", "reject"]
    comment: str  # the text to post, after any edits
    open_pr: bool = False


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
    model: str = ""  # which model answered, and whose
    tested: list[Tried] = []  # the commits the search looked at, oldest first
    culprit: Culprit | None = None
    suspect: Culprit | None = None  # found by the search but not confirmed
    explanation: str = ""  # why the culprit causes the bug, with the places it changed
    model_explained: bool = False  # else the explanation is Kulp's own sentence, or missing
    fix: Fix | None = None
    test_after: RunResult | None = None  # the test, with the fix in place
    suite_note: str = ""  # what the project's own tests said
    decision: Decision | None = None  # the maintainer's answer
    post_key: str = ""  # secret until posted; marks the comment as this run's
    posted_url: str = ""

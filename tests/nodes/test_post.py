import threading
import time

import pytest

from kulp.deps import Deps
from kulp.models import COMMENT_LIMIT, Culprit, Decision, Fix, ReproTest, RunState
from kulp.nodes.post import post, render_comment, safe_markdown
from kulp.services.github_mcp import GitHubError
from tests.fixtures.fakes import MemoryStore, bug_report

SHA = "0123456789abcdef0123456789abcdef01234567"
MARKER = "<!-- kulp-run:r1abcdef99 -->"
FIX = Fix(files={"pkg/a.py": "x = 1\n"}, diff="-x = 0\n+x = 1", source="model")
TEST = ReproTest(path="tests/test_kulp_7.py", code="def test_a():\n    boom()\n")


def a_run(**fields) -> RunState:
    return RunState(
        **{
            "run_id": "r1abcdef99",
            "issue_url": "https://github.com/o/r/issues/7",
            "head_sha": "abc123def4567890",
            "status": "approved",
            "report": bug_report(repo="o/r", issue_number=7, title="parse fails"),
            "test": TEST,
            "culprit": Culprit(sha=SHA, subject="Rename separate()", diff="+x"),
            "explanation": "It renamed it.",
            "fix": FIX,
            "suite_note": "the project's tests pass with the fix",
            "decision": Decision(action="approve", comment="Found it."),
            **fields,
        }
    )


class FakeGitHub:
    def __init__(self, comments=(), fails: dict | None = None, slow=0.0):
        self.existing, self.fails, self.slow = list(comments), fails or {}, slow
        self.sent, self.branches, self.pushed, self.prs, self.opened = [], [], [], [], 0
        self.changed, self.cannot_compare, self.compared = [], False, []

    def __call__(self):  # what deps.github is: something that opens a client
        self.opened += 1
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def _maybe_fail(self, what):
        if what in self.fails:
            raise GitHubError(self.fails[what])

    def comments(self, repo, number):
        self._maybe_fail("comments")
        found = list(self.existing)
        time.sleep(self.slow)
        return found

    def comment(self, repo, number, body):
        self._maybe_fail("comment")
        url = f"https://github.com/{repo}/issues/{number}#issuecomment-{len(self.existing) + 1}"
        self.sent.append(body)
        self.existing.append({"body": body, "html_url": url})
        return url

    def create_branch(self, repo, branch):
        self.branches.append(branch)

    def push_files(self, repo, branch, files, message):
        self.pushed.append((branch, files, message))

    def open_draft_pr(self, repo, title, body, head, base):
        self._maybe_fail("pr")
        self.prs.append({"title": title, "body": body, "head": head, "base": base})
        return "https://github.com/o/r/pull/8"

    def changed_files(self, repo, base, head):
        self.compared.append((repo, base, head))
        return None if self.cannot_compare else self.changed


def deps_for(github: FakeGitHub, store=None) -> Deps:
    store = store or MemoryStore()
    store.publish("r1abcdef99", {})
    store.decide("r1abcdef99", Decision(action="approve", comment="Found it."))
    return Deps(None, None, None, None, store=store, github=github,
                default_branch=lambda repo: "main", changed_files=github.changed_files)  # fmt: skip


WANTS_PR = Decision(action="approve", comment="Found it.", open_pr=True)


@pytest.mark.parametrize("decision", [None, Decision(action="reject", comment="no")])
def test_no_github_call_without_approval(decision):
    github = FakeGitHub()
    out = post(a_run(decision=decision), deps_for(github))
    assert out == {"status": "rejected"} and github.opened == 0 and github.sent == []


def test_comment_has_run_marker_and_approved_text():
    github = FakeGitHub()
    deps = deps_for(github)
    out = post(a_run(), deps)
    url = "https://github.com/o/r/issues/7#issuecomment-1"
    assert github.sent == [f"Found it.\n\n{MARKER}"]
    assert out == {"status": "posted", "posted_url": url}
    row = deps.store.get("r1abcdef99")
    assert (row["status"], row["url"]) == ("posted", url) and github.prs == [] and github.compared == []


def test_existing_marker_means_no_second_comment():
    already = {"body": f"Found it.\n\n{MARKER}", "html_url": "https://x/9"}
    github = FakeGitHub(comments=[{"html_url": "https://x/1"}, already])  # a comment can have no body at all
    out = post(a_run(decision=WANTS_PR), deps_for(github))
    assert github.sent == [] and github.prs == [] and github.pushed == []
    assert out == {"status": "posted", "posted_url": "https://x/9"}


def test_posting_twice_comments_once():
    github = FakeGitHub()
    deps = deps_for(github)
    assert post(a_run(), deps) == post(a_run(), deps)
    assert len(github.sent) == 1


def test_two_posts_at_the_same_moment_comment_once():
    github = FakeGitHub(slow=0.2)
    deps = deps_for(github)
    threads = [threading.Thread(target=post, args=(a_run(), deps)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(github.sent) == 1


def test_draft_pr_contains_fix_and_test():
    github = FakeGitHub()
    post(a_run(decision=WANTS_PR), deps_for(github))
    branch = "kulp/issue-7-r1abcdef"
    assert github.branches == [branch] and github.compared == [("o/r", "abc123def4567890", "main")]
    pushed_branch, files, message = github.pushed[0]
    assert pushed_branch == branch and files == {"pkg/a.py": "x = 1\n", TEST.path: TEST.code}
    assert message == "Proposed fix for #7"
    (pr,) = github.prs
    assert (pr["head"], pr["base"], pr["title"]) == (branch, "main", "Proposed fix for #7")
    assert "For #7." in pr["body"] and "Found it." in pr["body"]
    assert "Draft pull request: https://github.com/o/r/pull/8" in github.sent[0]


@pytest.mark.parametrize("state", [a_run(), a_run(decision=WANTS_PR, fix=None)])
def test_no_pull_request_unless_asked_for_and_there_is_a_fix(state):
    github = FakeGitHub()
    post(state, deps_for(github))
    assert github.prs == [] and github.branches == [] and len(github.sent) == 1


def test_files_that_changed_elsewhere_do_not_stop_the_pull_request():
    github = FakeGitHub()
    github.changed = ["README.md", "pkg/b.py"]
    post(a_run(decision=WANTS_PR), deps_for(github))
    assert len(github.prs) == 1 and "```diff" not in github.sent[0]


@pytest.mark.parametrize("changed", [["pkg/a.py"], [TEST.path], None])
def test_stale_base_skips_pr_and_includes_diff(changed):
    github = FakeGitHub()
    github.changed, github.cannot_compare = changed, changed is None
    post(a_run(decision=WANTS_PR), deps_for(github))
    assert github.prs == [] and github.branches == [] and github.pushed == []
    assert "```diff\n-x = 0\n+x = 1\n```" in github.sent[0]
    assert "No pull request was opened" in github.sent[0] and MARKER in github.sent[0]


def test_a_diff_already_in_the_comment_is_not_repeated():
    github = FakeGitHub()
    github.changed = ["pkg/a.py"]
    comment = "Found it.\n\n```diff\n-x = 0\n+x = 1\n```"
    post(a_run(decision=Decision(action="approve", comment=comment, open_pr=True)), deps_for(github))
    assert github.sent[0].count("+x = 1") == 1


def test_a_diff_too_long_for_github_is_left_out():
    github = FakeGitHub()
    github.changed = ["pkg/a.py"]
    long = Fix(files={"pkg/a.py": "x"}, diff="+" + "y" * COMMENT_LIMIT, source="model")
    post(a_run(decision=WANTS_PR, fix=long), deps_for(github))
    assert len(github.sent[0]) < COMMENT_LIMIT and "No pull request was opened" in github.sent[0]


def test_a_pull_request_already_open_does_not_stop_the_comment():
    github = FakeGitHub(fails={"pr": "422 Validation Failed: A pull request already exists for o:kulp/issue-7"})
    out = post(a_run(decision=WANTS_PR), deps_for(github))
    assert out["status"] == "posted" and "already open from branch `kulp/issue-7-r1abcdef`" in github.sent[0]


@pytest.mark.parametrize("what,decision", [("comments", WANTS_PR), ("pr", WANTS_PR), ("comment", WANTS_PR)])
def test_a_failure_leaves_the_run_unposted(what, decision):
    github = FakeGitHub(fails={what: "403 Resource not accessible"})
    deps = deps_for(github)
    with pytest.raises(GitHubError):
        post(a_run(decision=decision), deps)
    assert github.sent == [] and deps.store.get("r1abcdef99")["status"] == "approved"


@pytest.mark.parametrize(
    "text,safe",
    [
        ("cc @octocat", "cc `@octocat`"),
        ("thanks @bob.", "thanks `@bob`."),
        ("ask @org/core-team now", "ask `@org/core-team` now"),
        ("mail a@example.com", "mail a@example.com"),
        ("the `@pytest.mark` decorator", "the `@pytest.mark` decorator"),
        ("a stray ` then @octocat", "a stray ' then `@octocat`"),
        ("\\`@octocat`", "\\'`@octocat`'"),
        ("\\@octocat", "`@octocat`"),  # a backslash would otherwise escape the backtick that hides it
        ("``` \n@octocat", "''' \n`@octocat`"),
        ("~~~\nopen fence", "~ ~ ~\nopen fence"),
        ("<details> <!-- hidden", "&lt;details> &lt;!-- hidden"),
        ("`a.py:3` (name), `b.py:4`", "`a.py:3` (name), `b.py:4`"),
        ("", ""),
    ],
)
def test_mentions_are_neutralised(text, safe):
    assert safe_markdown(text) == safe


def test_the_comment_says_what_was_found_and_shows_the_test_and_fix():
    body = render_comment(a_run())
    assert "Commit 0123456789ab (Rename separate()) broke this." in body and "It renamed it." in body
    assert "```python\ndef test_a():\n    boom()\n```" in body
    assert "```diff\n-x = 0\n+x = 1\n```" in body and "the project's tests pass with the fix" in body


def test_revert_fix_is_labelled_as_a_revert():
    body = render_comment(a_run(fix=Fix(files={"a.py": "x"}, diff="-x", source="revert")))
    assert "Undoing commit 0123456789ab makes the test pass" in body


def test_code_with_backticks_stays_fenced():
    code = 'def test_a():\n    assert md() == "````python"\n'
    body = render_comment(a_run(test=ReproTest(path="t.py", code=code), fix=None))
    assert f"`````python\n{code.rstrip()}\n`````" in body


def test_untrusted_text_in_the_comment_cannot_notify_anyone():
    culprit = Culprit(sha=SHA, subject="ping @maintainers", diff="+x")
    body = render_comment(a_run(culprit=culprit, explanation="```\n@octocat did it", fix=None))
    assert "`@maintainers`" in body and "`@octocat`" in body and "```\n@" not in body


def test_an_unsure_run_says_so():
    body = render_comment(a_run(culprit=None, fix=None, explanation="", reason="flaky, ask @me"))
    assert "Could not say which commit broke this: flaky, ask `@me`" in body and "def test_a" in body


def test_a_huge_change_is_left_out_of_the_comment():
    body = render_comment(a_run(fix=Fix(files={"a.py": "x"}, diff="+" + "y" * COMMENT_LIMIT, source="model")))
    assert len(body) < COMMENT_LIMIT and "too long to show here" in body and "def test_a" in body

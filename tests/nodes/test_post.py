import threading
import time

import pytest

from kulp.deps import Deps
from kulp.models import COMMENT_LIMIT, Culprit, Decision, Fix, ReproTest, RunResult, RunState, Tried
from kulp.nodes.post import post, render_comment, render_evidence, safe_markdown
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
            "head_run": RunResult(outcome="failed", exception_type="ValueError", log_tail="E  ValueError: bad date"),
            "test_after": RunResult(outcome="passed", log_tail="1 passed in 0.01s"),
            "model": "tiny (groq)",
            "tested": [
                Tried(sha="bbbb2222", subject="Add a | b @bob", verdict="good", back=9, order=1),
                Tried(sha="cccc3333", subject="Tidy", verdict="skip", back=5, order=2),
                Tried(sha=SHA, subject="Rename separate()", verdict="bad", back=4, order=3),
                Tried(sha="aaaa1111", subject="Release", verdict="bad", back=0, order=0),
            ],
            "culprit": Culprit(sha=SHA, subject="Rename separate()", diff="+x"),
            "explanation": "It renamed it.",
            "model_explained": True,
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
        self.attached = {}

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
        found = [comment for comment in self.existing if comment.get("number", 7) == number]
        time.sleep(self.slow)
        return found

    def comment(self, repo, number, body):
        self._maybe_fail("comment")
        url = f"https://github.com/{repo}/issues/{number}#issuecomment-{len(self.existing) + 1}"
        self.sent.append(body)
        self.existing.append({"body": body, "html_url": url, "number": number})
        return url

    def create_branch(self, repo, branch):
        self.branches.append(branch)

    def push_files(self, repo, branch, files, message):
        self.pushed.append((branch, files, message))

    def open_pr(self, repo, title, body, head, base):
        self._maybe_fail("pr")
        self.prs.append({"title": title, "body": body, "head": head, "base": base})
        return "https://github.com/o/r/pull/8"

    def attach(self, repo, number, name, body):  # like the real one, the same name replaces
        if "attach" in self.fails:
            raise RuntimeError(self.fails["attach"])
        self.attached[(repo, number, name)] = body

    def pull_request_url(self, repo, branch):
        return f"https://github.com/{repo}/pull/8"

    def changed_files(self, repo, base, head):
        self.compared.append((repo, base, head))
        return None if self.cannot_compare else self.changed


def deps_for(github: FakeGitHub, store=None, decision: Decision | None = None) -> Deps:
    store = store or MemoryStore()
    store.publish("r1abcdef99", {})
    store.decide("r1abcdef99", decision or Decision(action="approve", comment="Found it."))
    return Deps(None, None, None, None, store=store, github=github,
                default_branch=lambda repo: "main", changed_files=github.changed_files,
                attach=github.attach, pull_request_url=github.pull_request_url)  # fmt: skip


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


def test_a_strangers_marker_neither_passes_for_the_post_nor_blocks_it():
    planted = [{"body": text, "html_url": "https://x/9"} for text in (MARKER, f"{MARKER}\nFound it.", "Found it.\n\n" + MARKER)]
    github = FakeGitHub(comments=planted)  # a stranger sees the run id, never the key
    out = post(a_run(post_key="k3y"), deps_for(github))
    assert github.sent == ["Found it.\n\n<!-- kulp-run:r1abcdef99:k3y -->"] and out["posted_url"] != "https://x/9"


def test_a_different_comment_from_an_earlier_approval_is_not_passed_off_as_this_one():
    github = FakeGitHub(comments=[{"body": f"Something else.\n\n{MARKER}", "html_url": "https://x/9"}])
    deps = deps_for(github)
    with pytest.raises(GitHubError, match="different comment: https://x/9"):
        post(a_run(), deps)
    assert github.sent == [] and deps.store.get("r1abcdef99")["status"] == "approved"


@pytest.mark.parametrize("status", ["awaiting_approval", "rejected"])
def test_nothing_is_posted_once_the_run_is_no_longer_approved(status):
    github = FakeGitHub()
    deps = deps_for(github)
    deps.store.rows["r1abcdef99"]["status"] = status
    with pytest.raises(GitHubError, match="no longer approved"):
        post(a_run(), deps)
    assert github.sent == []


def test_existing_marker_means_no_second_comment():
    already = {"body": f"Found it.\n\n{MARKER}", "html_url": "https://x/9"}
    github = FakeGitHub(comments=[{"html_url": "https://x/1"}, already])  # a comment can have no body at all
    out = post(a_run(decision=WANTS_PR), deps_for(github, decision=WANTS_PR))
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


def test_the_pull_request_contains_fix_and_test():
    github = FakeGitHub()
    post(a_run(decision=WANTS_PR), deps_for(github, decision=WANTS_PR))
    branch = "kulp/issue-7-r1abcdef"
    assert github.branches == [branch] and github.compared == [("o/r", "abc123def4567890", "main")] * 2
    pushed_branch, files, message = github.pushed[0]
    assert pushed_branch == branch and files == {"pkg/a.py": "x = 1\n", TEST.path: TEST.code}
    assert message == "Proposed fix for #7"
    (pr,) = github.prs
    assert (pr["head"], pr["base"], pr["title"]) == (branch, "main", "Proposed fix for #7")
    assert "For #7." in pr["body"] and "Found it." not in pr["body"]  # the comment is on the issue only
    assert "Pull request: https://github.com/o/r/pull/8" in github.sent[0]


EVIDENCE = ("o/r", 8, "Kulp evidence")


def test_the_evidence_is_attached_to_the_pull_request():
    github, state = FakeGitHub(), a_run(decision=WANTS_PR)
    post(state, deps_for(github, decision=WANTS_PR))
    assert github.attached == {EVIDENCE: render_evidence(state)} and len(github.sent) == 1


def test_evidence_that_cannot_be_attached_goes_in_a_comment_once():
    github, state = FakeGitHub(fails={"attach": "404 Not Found"}), a_run(decision=WANTS_PR)
    deps = deps_for(github, decision=WANTS_PR)
    write = github.comment
    github.comment = lambda repo, number, body: write(repo, number, body) if number == 8 else 1 / 0
    with pytest.raises(ZeroDivisionError):  # the evidence got there, the comment on the issue did not
        post(state, deps)
    github.comment, github.fails["pr"] = write, "422 A pull request already exists"
    assert post(state, deps)["status"] == "posted"
    assert [comment["number"] for comment in github.existing] == [8, 7]
    assert render_evidence(state) in github.sent[0] and "Pull request:" in github.sent[1]


def test_nothing_is_attached_without_a_pull_request():
    github = FakeGitHub()
    github.cannot_compare = True
    post(a_run(decision=WANTS_PR), deps_for(github, decision=WANTS_PR))
    post(a_run(), deps_for(FakeGitHub()))
    assert github.attached == {} and len(github.sent) == 1


@pytest.mark.parametrize("state", [a_run(), a_run(decision=WANTS_PR, fix=None)])
def test_no_pull_request_unless_asked_for_and_there_is_a_fix(state):
    github = FakeGitHub()
    post(state, deps_for(github, decision=state.decision))
    assert github.prs == [] and github.branches == [] and len(github.sent) == 1


def test_a_default_branch_that_moves_while_the_branch_is_made_stops_the_push():
    github = FakeGitHub()
    github.create_branch = lambda repo, branch: github.changed.append("pkg/a.py")
    post(a_run(decision=WANTS_PR), deps_for(github, decision=WANTS_PR))
    assert github.pushed == [] and github.prs == [] and "moved" in github.sent[0]


def test_files_that_changed_elsewhere_do_not_stop_the_pull_request():
    github = FakeGitHub()
    github.changed = ["README.md", "pkg/b.py"]
    post(a_run(decision=WANTS_PR), deps_for(github, decision=WANTS_PR))
    assert len(github.prs) == 1 and "```diff" not in github.sent[0]


@pytest.mark.parametrize("changed", [["pkg/a.py"], [TEST.path], None])
def test_stale_base_skips_pr_and_includes_diff(changed):
    github = FakeGitHub()
    github.changed, github.cannot_compare = changed, changed is None
    post(a_run(decision=WANTS_PR), deps_for(github, decision=WANTS_PR))
    assert github.prs == [] and github.branches == [] and github.pushed == []
    assert "```diff\n-x = 0\n+x = 1\n```" in github.sent[0]
    assert "No pull request was opened" in github.sent[0] and MARKER in github.sent[0]


def test_a_diff_already_in_the_comment_is_not_repeated():
    github = FakeGitHub()
    github.changed = ["pkg/a.py"]
    comment = "Found it.\n\n```diff\n-x = 0\n+x = 1\n```"
    want = Decision(action="approve", comment=comment, open_pr=True)
    post(a_run(decision=want), deps_for(github, decision=want))
    assert github.sent[0].count("+x = 1") == 1


def test_a_diff_too_long_for_github_is_left_out():
    github = FakeGitHub()
    github.changed = ["pkg/a.py"]
    long = Fix(files={"pkg/a.py": "x"}, diff="+" + "y" * COMMENT_LIMIT, source="model")
    post(a_run(decision=WANTS_PR, fix=long), deps_for(github, decision=WANTS_PR))
    assert len(github.sent[0]) < COMMENT_LIMIT and "No pull request was opened" in github.sent[0]


def test_a_pull_request_already_open_does_not_stop_the_comment():
    github = FakeGitHub(fails={"pr": "422 Validation Failed: A pull request already exists for o:kulp/issue-7"})
    out = post(a_run(decision=WANTS_PR), deps_for(github, decision=WANTS_PR))
    assert out["status"] == "posted" and "Pull request: https://github.com/o/r/pull/8" in github.sent[0]
    assert list(github.attached) == [EVIDENCE]  # the earlier try may have stopped before attaching it


@pytest.mark.parametrize("what,decision", [("comments", WANTS_PR), ("pr", WANTS_PR), ("comment", WANTS_PR)])
def test_a_failure_leaves_the_run_unposted(what, decision):
    github = FakeGitHub(fails={what: "403 Resource not accessible"})
    deps = deps_for(github, decision=decision)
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
    assert "```diff\n-x = 0\n+x = 1\n```" in body


def test_the_comment_has_a_table_of_what_was_run():
    body = render_comment(a_run())
    assert "| New test on `abc123def456` | ❌ fails with `ValueError` |" in body
    assert "| New test with the fix | ✅ passes |" in body
    assert "| The project's own tests | ✅ The project's tests pass with the fix |" in body
    assert body.count("<details>") == body.count("</details>") == 1


def test_a_comment_without_a_fix_claims_nothing_about_one():
    body = render_comment(a_run(fix=None, test_after=None, suite_note="no fix passed; the last one tried: a | b"))
    assert "❌ fails with" in body and "fix" not in body.lower()


def test_a_table_cell_cannot_break_out_of_the_table():
    body = render_comment(a_run(suite_note="one | two\nthree @bob"))
    assert "| ✅ One \\| two three `@bob` |" in body


def test_the_comment_says_which_part_a_model_wrote():
    assert "written by a model" in render_comment(a_run())
    assert "written by a model" not in render_comment(a_run(explanation="", model_explained=False, fix=None))
    stock = render_evidence(a_run(model_explained=False))  # the sentence Kulp writes when the model has no answer
    assert "The fix was written by a model" in stock and "explanation" not in stock


@pytest.mark.parametrize("render", [render_comment, render_evidence])
@pytest.mark.parametrize("fields", [{}, {"explanation": "", "model_explained": False, "fix": None}])
def test_what_is_posted_says_it_comes_from_kulp(render, fields):
    assert "Kulp checked this by running the code, and a maintainer approved it." in render(a_run(**fields))


def test_the_evidence_shows_everything_that_was_run():
    text = render_evidence(a_run())
    for wanted in (
        "`tiny (groq)`",
        "r1abcdef99",
        "abc123def4567890",
        "https://github.com/o/r/issues/7",
        "| bbbb2222 | Add a \\| b `@bob` | ✅ passes |",
        "| cccc3333 | Tidy | ❔ no clear answer |",
        f"| {SHA} | Rename separate() | ❌ fails, and is where it starts |",
        "| aaaa1111 | Release | ❌ fails |",
        "| New test with 0123456789ab undone | ✅ passes |",
        "tested 4 of the 10 commits",
        "```text\nE  ValueError: bad date\n```",
        "```text\n1 passed in 0.01s\n```",
    ):
        assert wanted in text, wanted


def test_evidence_of_a_run_saved_before_it_was_recorded_still_renders():
    text = render_evidence(a_run(model="", tested=[], head_run=None, test_after=None))
    assert "Commits tested" not in text and "Test output" not in text and "``" not in text.replace("```", "")


def test_test_output_cannot_break_the_evidence():
    log = "\x1b[31mred\x00 \ud800\n```\n</details> @octocat"
    text = render_evidence(a_run(head_run=RunResult(outcome="failed", log_tail=log)))
    assert "````text\n[31mred \n```\n</details> @octocat\n````" in text
    text.encode("utf-8")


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

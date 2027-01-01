import io
import json
import urllib.request

import pytest

from scripts.check_issues import graphql_view, problems, read_urls


def node(body="b", comments=(("old", "2020-01-01T00:00:00Z"), ("new", "2021-01-01T00:00:00Z"))):
    nodes = [{"body": text, "updatedAt": when} for text, when in comments]
    return {"__typename": "Issue", "title": "t", "body": body, "comments": {"totalCount": len(nodes), "nodes": nodes}}


def reader(body="b", comments=("old", "new"), before=("old",), error=None):
    """A stand-in for fetch_issue: `before` is what it returns when as_of is set."""

    def read(as_of=None):
        if error:
            raise error
        return {"title": "t", "body": body, "comments": list(before if as_of else comments)}

    return read


def test_matching_issue_has_no_problems():
    assert problems(node(), reader()) == []


def test_issue_without_comments_or_body_is_fine():
    assert problems(node(body="", comments=()), reader(body="", comments=(), before=())) == []


def test_differences_are_named_without_showing_the_text():
    found = problems(node(), reader(body="secret words", comments=("old",)))
    assert found == ["body differs", "comments differ: 1 read, 2 on GitHub"]


def test_as_of_that_keeps_too_much_is_a_problem():
    assert problems(node(), reader(before=("old", "new"))) == ["as_of kept 2 comments, expected 1"]


def test_failing_read_is_a_problem():
    assert problems(node(), reader(error=RuntimeError("boom"))) == ["read failed: RuntimeError: boom"]


@pytest.mark.parametrize(
    "github_view, error",
    [({"__typename": "PullRequest"}, ValueError("x is a pull request")), (None, RuntimeError("404"))],
)
def test_refusals_match_what_github_says(github_view, error):
    assert problems(github_view, reader(error=error)) == []
    assert problems(github_view, reader()) == [f"should have raised {type(error).__name__}"]


def test_wrong_kind_of_error_is_a_problem():
    assert problems(None, reader(error=KeyError("title"))) == ["should have raised RuntimeError, raised KeyError"]


def test_read_urls_skips_comments_and_blank_lines(tmp_path):
    listing = tmp_path / "issues.txt"
    listing.write_text("# heading\n\nhttps://github.com/a/b/issues/1\n", encoding="utf-8")
    assert read_urls(listing) == ["https://github.com/a/b/issues/1"]


def replying(monkeypatch, *nodes):
    """GraphQL answers with each node in turn. Gives the variables that were sent."""
    sent, waiting = [], list(nodes)

    def urlopen(request, timeout):
        sent.append(json.loads(request.data)["variables"])
        return io.BytesIO(json.dumps({"data": {"repository": {"issueOrPullRequest": waiting.pop(0)}}}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return sent


def page(bodies, cursor=None):
    info = {"hasNextPage": cursor is not None, "endCursor": cursor}
    return {"__typename": "Issue", "title": "t", "body": "b",
            "comments": {"pageInfo": info, "nodes": [{"body": one} for one in bodies]}}  # fmt: skip


def test_graphql_view_reads_every_page_of_comments(monkeypatch):
    sent = replying(monkeypatch, page(["a"], "next"), page(["b"]))
    node = graphql_view("o", "r", 1, "token")
    assert [one["body"] for one in node["comments"]["nodes"]] == ["a", "b"]
    assert [variables["after"] for variables in sent] == [None, "next"]


def test_graphql_view_passes_on_nothing_and_pull_requests(monkeypatch):
    replying(monkeypatch, None, {"__typename": "PullRequest"})
    assert graphql_view("o", "r", 1, "token") is None
    assert graphql_view("o", "r", 2, "token") == {"__typename": "PullRequest"}

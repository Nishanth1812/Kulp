import io
import json
import urllib.error
import urllib.request

import pytest

from kulp.services.github import fetch_issue, parse_issue_url


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/a/b/issues/7",
        "https://github.com/a/b/issues/7/",
        "https://github.com/a/b/issues/7#issuecomment-12",
        "  https://github.com/a/b/issues/7\n",
    ],
)
def test_parse_issue_url(url):
    assert parse_issue_url(url) == ("a", "b", 7)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/a/b/pull/7",
        "https://evil.com/a/b/issues/7",
        "https://github.com.evil.com/a/b/issues/7",
        "http://github.com/a/b/issues/7",
        "https://github.com/a/../issues/7",
        "https://github.com/a/b/issues/x",
        "a/b#7",
        "",
    ],
)
def test_parse_issue_url_rejects(url):
    with pytest.raises(ValueError, match="issue URL"):
        parse_issue_url(url)


def pages(issue=None, comments=()):
    """A stand-in for GitHub: answers the two paths fetch_issue asks for."""
    answers = {
        "/repos/a/b/issues/7": issue or {"title": "t", "body": None},
        "/repos/a/b/issues/7/comments": list(comments),
    }
    return lambda path, token: answers[path]


def comment(body, created, updated=None):
    return {"body": body, "created_at": created, "updated_at": updated or created}


def test_fetch_issue_returns_title_body_and_comments():
    get = pages({"title": "t", "body": "b"}, [comment("c", "2020-01-01T00:00:00Z")])
    assert fetch_issue("a", "b", 7, get=get) == {"title": "t", "body": "b", "comments": ["c"]}


def test_fetch_issue_turns_missing_text_into_empty_strings():
    get = pages(comments=[comment(None, "2020-01-01T00:00:00Z")])
    assert fetch_issue("a", "b", 7, get=get) == {"title": "t", "body": "", "comments": [""]}


def test_fetch_issue_drops_comments_from_as_of_on():
    get = pages(
        comments=[
            comment("old", "2020-01-01T00:00:00Z"),
            comment("same moment", "2020-06-01T00:00:00Z"),
            comment("fixed by #9", "2021-01-01T00:00:00Z"),
        ]
    )
    assert fetch_issue("a", "b", 7, as_of="2020-06-01T00:00:00Z", get=get)["comments"] == ["old"]


def test_fetch_issue_drops_old_comments_edited_after_as_of():
    get = pages(comments=[comment("edit: fixed by #9", "2020-01-01T00:00:00Z", "2021-01-01T00:00:00Z")])
    assert fetch_issue("a", "b", 7, as_of="2020-06-01T00:00:00Z", get=get)["comments"] == []


def test_fetch_issue_compares_times_not_text():
    # 05:00 at +05:30 is 23:30 the day before in UTC, so the comment below comes after it.
    get = pages(comments=[comment("later", "2020-05-31T23:45:00Z")])
    assert fetch_issue("a", "b", 7, as_of="2020-06-01T05:00:00+05:30", get=get)["comments"] == []


def test_fetch_issue_rejects_a_pull_request():
    get = pages({"title": "t", "body": "b", "pull_request": {}})
    with pytest.raises(ValueError, match="pull request"):
        fetch_issue("a", "b", 7, get=get)


@pytest.fixture
def sent(monkeypatch):
    """Catch the requests that would have gone to GitHub."""
    requests = []

    def urlopen(request, timeout):
        requests.append(request)
        body = {"title": "t", "body": "b"} if "/comments" not in request.full_url else []
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return requests


def test_requests_go_to_the_github_api(sent):
    fetch_issue("a", "b", 7)
    assert [r.full_url for r in sent] == [
        "https://api.github.com/repos/a/b/issues/7?per_page=100",
        "https://api.github.com/repos/a/b/issues/7/comments?per_page=100",
    ]
    assert not sent[0].has_header("Authorization")


def test_token_is_sent_but_not_carried_to_a_redirect(sent):
    fetch_issue("a", "b", 7, token="secret")
    assert sent[0].unredirected_hdrs["Authorization"] == "Bearer secret"
    assert "Authorization" not in sent[0].headers


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.HTTPError("url", 404, "Not Found", {}, None),
        urllib.error.URLError("no network"),
        TimeoutError("timed out"),
    ],
)
def test_github_failure_names_the_request(monkeypatch, error):
    def urlopen(request, timeout):
        raise error

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(RuntimeError, match="GitHub request /repos/a/b/issues/7 failed"):
        fetch_issue("a", "b", 7)

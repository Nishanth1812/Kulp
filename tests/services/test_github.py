import email.message
import io
import json
import time
import urllib.error
import urllib.request
import urllib.response

import pytest

from kulp.services.github import (
    attach,
    changed_files,
    default_branch,
    dispatch_resume,
    fetch_issue,
    parse_issue_url,
    pull_request_url,
    render_markdown,
)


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

    def getter(path, token):
        base = path.split("?", 1)[0]
        return answers[base]

    return getter


def comment(body, created, updated=None):
    return {"body": body, "created_at": created, "updated_at": updated or created}


def test_fetch_issue_returns_title_body_and_comments():
    get = pages({"title": "t", "body": "b"}, [comment("c", "2020-01-01T00:00:00Z")])
    assert fetch_issue("a", "b", 7, get=get) == {"title": "t", "body": "b", "comments": ["c"]}


def test_fetch_issue_reads_every_comment_page():
    bodies = [comment(str(n), "2020-01-01T00:00:00Z") for n in range(150)]

    def get(path, token):
        if path == "/repos/a/b/issues/7":
            return {"title": "t", "body": "b"}
        page = int(path.partition("page=")[2]) if "page=" in path else 1
        start = (page - 1) * 100
        return bodies[start : start + 100]

    assert fetch_issue("a", "b", 7, get=get)["comments"] == [str(n) for n in range(150)]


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


def reply(request, code=200, body=None, location=None, raw=None, kind=None):
    headers = email.message.Message()
    if kind:
        headers["content-type"] = kind
    if location:
        headers["location"] = location
    data = io.BytesIO(json.dumps(body).encode() if raw is None else raw)
    response = urllib.response.addinfourl(data, headers, request.full_url, code)
    response.msg = "reason"
    return response


@pytest.fixture
def github(monkeypatch):
    """Stand in for the network. Set `answer` to change what GitHub says."""

    class Fake:
        requests = []

        def answer(self, request):
            empty = [] if "/comments" in request.full_url else {"title": "t", "body": "b"}
            return reply(request, body=empty)

    fake = Fake()
    monkeypatch.setattr(time, "sleep", lambda seconds: None)  # between the retries of a read

    def https_open(handler, request):
        fake.requests.append(request)
        return fake.answer(request)

    def http_open(handler, request):
        assert not request.has_header("Authorization"), "token sent without encryption"
        raise urllib.error.URLError("plain http is refused in tests")

    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", https_open)
    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", http_open)
    return fake


def test_requests_go_to_the_github_api(github):
    fetch_issue("a", "b", 7)
    assert [r.full_url for r in github.requests] == [
        "https://api.github.com/repos/a/b/issues/7?per_page=100",
        "https://api.github.com/repos/a/b/issues/7/comments?page=1&per_page=100",
    ]
    assert not github.requests[0].has_header("Authorization")


def test_token_is_sent(github):
    fetch_issue("a", "b", 7, token="secret")
    assert [r.get_header("Authorization") for r in github.requests] == ["Bearer secret"] * 2


def redirect_once(github, location):
    """GitHub answers the first request with "it has moved to `location`"."""
    normal = github.answer
    github.answer = lambda request: (
        reply(request, code=301, location=location) if request.full_url == github.requests[0].full_url else normal(request)
    )


def test_token_follows_a_renamed_repository(github):
    redirect_once(github, "https://api.github.com/repositories/1/issues/7?per_page=100")
    assert fetch_issue("a", "b", 7, token="secret")["title"] == "t"
    assert github.requests[1].get_header("Authorization") == "Bearer secret"


@pytest.mark.parametrize(
    "location",
    ["https://evil.com/x", "https://api.github.com.evil.com/x", "http://api.github.com/x"],
)
def test_token_is_not_carried_anywhere_else(github, location):
    redirect_once(github, location)
    if location.startswith("https"):
        fetch_issue("a", "b", 7, token="secret")
        assert not github.requests[1].has_header("Authorization")
    else:  # the fake refuses plain http and checks no token came with it
        with pytest.raises(RuntimeError):
            fetch_issue("a", "b", 7, token="secret")


@pytest.mark.parametrize("code", [404, 403])
def test_http_error_names_the_request(github, code):
    github.answer = lambda request: reply(request, code=code)
    with pytest.raises(RuntimeError, match="GitHub request /repos/a/b/issues/7 failed"):
        fetch_issue("a", "b", 7)


@pytest.mark.parametrize("error", [urllib.error.URLError("no network"), TimeoutError("timed out")])
def test_network_failure_names_the_request(github, error):
    def answer(request):
        raise error

    github.answer = answer
    with pytest.raises(RuntimeError, match="GitHub request /repos/a/b/issues/7 failed"):
        fetch_issue("a", "b", 7)


def answers(value, asked=None):
    def get(path, token):
        if asked is not None:
            asked.append((path, token))
        return value

    return get


@pytest.mark.parametrize("status", ["ahead", "identical"])
def test_changed_files_names_both_sides_of_a_rename(status):
    files = [{"filename": "a.py"}, {"filename": "new.py", "previous_filename": "old.py"}]
    asked = []
    found = changed_files("o/r", "abc", "release/1#2", "tok", get=answers({"status": status, "files": files}, asked))
    assert found == ["a.py", "new.py", "old.py"]
    assert asked == [("/repos/o/r/compare/abc...release/1%232", "tok")]


@pytest.mark.parametrize(
    "reply",
    [
        {"status": "diverged", "files": []},  # history was rewritten
        {"status": "behind", "files": []},
        {"status": "ahead", "files": [{"filename": f"{n}.py"} for n in range(300)]},  # GitHub lists no more
    ],
)
def test_changed_files_says_when_it_cannot_tell(reply):
    assert changed_files("o/r", "abc", "main", get=answers(reply)) is None


def test_default_branch_is_read_from_the_repository():
    asked = []
    assert default_branch("o/r", "tok", get=answers({"default_branch": "trunk"}, asked)) == "trunk"
    assert asked == [("/repos/o/r", "tok")]


def test_attach_replaces_the_artifact_of_that_name():
    sent = []
    attach("o/r", 8, "Kulp evidence", "text", "tok", send=lambda *args: sent.append(args))
    assert sent == [("/repos/o/r/pulls/8/artifacts/Kulp%20evidence", "tok", {"body": "text"})]


def test_attaching_sends_json_with_put(github):
    attach("o/r", 8, "Kulp evidence", "caf\u00e9", "tok")
    (request,) = github.requests
    assert request.get_method() == "PUT" and json.loads(request.data) == {"body": "caf\u00e9"}
    assert request.full_url == "https://api.github.com/repos/o/r/pulls/8/artifacts/Kulp%20evidence"
    assert request.get_header("Content-type") == "application/json"


def test_the_pull_request_of_a_branch_is_looked_up():
    asked = []

    def get(path, token):
        asked.append((path, token))
        return [{"html_url": "https://github.com/o/r/pull/8"}]

    assert pull_request_url("o/r", "kulp/issue-7-abc", "tok", get) == "https://github.com/o/r/pull/8"
    assert asked == [("/repos/o/r/pulls?state=all&head=o%3Akulp/issue-7-abc", "tok")]


def test_a_branch_without_a_pull_request_is_an_error():
    with pytest.raises(RuntimeError, match="kulp/x"):
        pull_request_url("o/r", "kulp/x", get=lambda path, token: [])


def test_a_path_with_its_own_query_keeps_it(github):
    github.answer = lambda request: reply(request, body=[{"html_url": "u"}])
    assert pull_request_url("o/r", "b") == "u"
    assert github.requests[0].full_url.endswith("/pulls?state=all&head=o%3Ab&per_page=100")


def test_markdown_is_rendered_by_github_as_a_comment_on_that_repository(github):
    github.answer = lambda request: reply(request, raw="<p>caf\u00e9</p>".encode(), kind="text/html; charset=utf-8")
    assert render_markdown("caf\u00e9", "o/r", "tok") == "<p>caf\u00e9</p>"
    (request,) = github.requests
    assert (request.get_method(), request.full_url) == ("POST", "https://api.github.com/markdown")
    assert json.loads(request.data) == {"text": "caf\u00e9", "mode": "gfm", "context": "o/r"}


@pytest.mark.parametrize("raw", [b"<html>", b"", b"\xff"])
def test_a_reply_that_is_not_json_is_an_ordinary_failure(github, raw):
    github.answer = lambda request: reply(request, raw=raw)
    with pytest.raises(RuntimeError, match="/artifacts/Evidence failed"):  # the caller has a plan for this one
        attach("o/r", 4, "Evidence", "text")


def test_a_preview_that_is_not_html_is_refused(github):
    github.answer = lambda request: reply(request, raw=b"<script>", kind="text/plain")
    with pytest.raises(RuntimeError, match="not HTML"):
        render_markdown("x", "o/r", "tok")


def test_a_read_is_tried_again_when_github_stumbles_and_a_write_is_not(github):
    normal = github.answer
    github.answer = lambda request: reply(request, code=502) if len(github.requests) == 1 else normal(request)
    assert fetch_issue("a", "b", 7)["title"] == "t"
    github.requests.clear()
    github.answer = lambda request: reply(request, code=502)
    with pytest.raises(RuntimeError, match="dispatches failed"):
        dispatch_resume("o/demo", "tok", "abc123")
    assert len(github.requests) == 1


def test_a_rate_limit_says_so_and_is_not_hammered(github):
    github.answer = lambda request: reply(request, code=429)
    with pytest.raises(RuntimeError, match="rate limited"):
        fetch_issue("a", "b", 7)
    assert len(github.requests) == 1


def test_the_open_pull_request_is_preferred():
    found = [{"html_url": "old", "state": "closed", "number": 9}, {"html_url": "new", "state": "open", "number": 4}]
    assert pull_request_url("o/r", "b", get=lambda path, token: found) == "new"


def test_a_resume_is_asked_for_with_the_run_id_and_nothing_else(github):
    github.answer = lambda request: reply(request, code=204, raw=b"")
    dispatch_resume("o/demo", "tok", "abc123")
    (request,) = github.requests
    assert (request.get_method(), request.full_url) == ("POST", "https://api.github.com/repos/o/demo/dispatches")
    assert json.loads(request.data) == {"event_type": "kulp-resume", "client_payload": {"run_id": "abc123"}}
    assert request.get_header("Authorization") == "Bearer tok"


def test_a_resume_github_refuses_is_a_failure(github):
    github.answer = lambda request: reply(request, code=403, body={})
    with pytest.raises(RuntimeError, match="dispatches failed"):
        dispatch_resume("o/demo", "tok", "abc123")


def test_a_token_pasted_with_a_new_line_still_works(github):
    github.answer = lambda request: reply(request, code=204, raw=b"")
    dispatch_resume("o/demo", " tok\n", "abc123")
    assert github.requests[0].get_header("Authorization") == "Bearer tok"


@pytest.mark.parametrize("token", ["to\nk", "to k\tk", "tok\u00e9"])
def test_a_broken_token_is_refused_without_being_printed(github, token):
    with pytest.raises(RuntimeError) as refused:
        dispatch_resume("o/demo", token, "abc123")
    assert "to" not in str(refused.value).replace("token", "") and github.requests == []

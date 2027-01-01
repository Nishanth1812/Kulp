"""GitHub's REST API: reading, and the one write its MCP server has no tool for."""

import json
import re
import time
import urllib.request
from collections.abc import Callable
from datetime import datetime
from http.client import HTTPException
from urllib.parse import quote

API = "https://api.github.com"
# The parts end up in an API path and a clone address, so only GitHub's own name characters pass.
ISSUE_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9-]+)/(?!\.\.?/)([A-Za-z0-9._-]+)/issues/([0-9]+)/?(?:[?#].*)?"
)


def parse_issue_url(url: str) -> tuple[str, str, int]:
    """Split an issue address into owner, repository and issue number."""
    match = ISSUE_URL.fullmatch(url.strip())
    if not match:
        raise ValueError(f"Not a GitHub issue URL: {url}")
    owner, repo, number = match.groups()
    return owner, repo, int(number)


class _Redirects(urllib.request.HTTPRedirectHandler):
    """Keep the token when GitHub's API redirects to itself, as it does for renamed repositories."""

    def redirect_request(self, request, fp, code, msg, headers, new_url):
        moved = super().redirect_request(request, fp, code, msg, headers, new_url)
        if moved and new_url.startswith(f"{API}/") and request.has_header("Authorization"):
            moved.add_unredirected_header("Authorization", request.get_header("Authorization"))
        return moved


_opener = urllib.request.build_opener(_Redirects)


def _send(path: str, token: str | None, request: urllib.request.Request, read: Callable = json.load):
    request.add_header("Accept", "application/vnd.github+json")
    request.add_header("User-Agent", "kulp")
    if token:
        token = token.strip()  # a pasted one often ends with a new line
        if not token.isascii() or not token.isprintable() or " " in token:  # the library's error would print it
            raise RuntimeError(f"GitHub request {path} failed: the token holds characters no token has")
        # Unredirected, so urllib never copies the token to another address by itself.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    tries = 3 if request.get_method() == "GET" else 1  # a write may have happened even if its answer was lost
    for attempt in range(1, tries + 1):
        try:
            with _opener.open(request, timeout=30) as response:
                return read(response)
        # OSError covers HTTP errors, no network and timeouts; the others, a reply cut off or not what was asked for
        except (OSError, HTTPException, ValueError) as error:
            status = getattr(error, "code", None)
            wait = (getattr(error, "headers", None) or {}).get("Retry-After")
            if status == 429 or (status == 403 and wait):
                later = f"try again in {wait} seconds" if wait else "try again later"
                raise RuntimeError(f"GitHub request {path} was rate limited: {later}") from error
            passing = isinstance(error, OSError) and (status is None or status >= 500)
            if attempt == tries or not passing:
                raise RuntimeError(f"GitHub request {path} failed: {error}") from error
            time.sleep(attempt)


def _get_json(path: str, token: str | None):
    more = "&" if "?" in path else "?"
    return _send(path, token, urllib.request.Request(f"{API}{path}{more}per_page=100"))


def _with_body(method: str, path: str, body: dict) -> urllib.request.Request:
    headers = {"Content-Type": "application/json"}
    return urllib.request.Request(f"{API}{path}", json.dumps(body).encode(), headers, method=method)


def _put_json(path: str, token: str | None, body: dict):
    return _send(path, token, _with_body("PUT", path, body))


def fetch_issue(
    owner: str,
    repo: str,
    number: int,
    token: str | None = None,
    as_of: str | None = None,
    get: Callable = _get_json,
) -> dict:
    """Return the issue's title, body and comments.

    `as_of` is a timestamp. Comments written or edited from then on are left out,
    so a benchmark run cannot read the answer from the later discussion.
    """
    path = f"/repos/{owner}/{repo}/issues/{number}"
    issue = get(path, token)
    if "pull_request" in issue:  # GitHub serves pull requests from the issues address too
        raise ValueError(f"{owner}/{repo}#{number} is a pull request, not an issue")
    comments = []
    for page in range(1, 51):
        batch = get(f"{path}/comments?page={page}", token)
        if not batch:
            break
        comments.extend(batch)
        if len(batch) < 100:
            break
    if as_of:
        cutoff = datetime.fromisoformat(as_of)
        comments = [c for c in comments if datetime.fromisoformat(c["updated_at"]) < cutoff]
    return {
        "title": issue["title"],
        "body": issue["body"] or "",
        "comments": [c["body"] or "" for c in comments],
    }


def default_branch(repo: str, token: str | None = None, get: Callable = _get_json) -> str:
    return get(f"/repos/{repo}", token)["default_branch"]


def changed_files(
    repo: str, base: str, head: str, token: str | None = None, get: Callable = _get_json
) -> list[str] | None:
    """The files changed from `base` to `head`, or None if GitHub cannot say."""
    found = get(f"/repos/{repo}/compare/{quote(base)}...{quote(head)}", token)
    files = found.get("files", [])
    # Rewritten history compares from an older point, and no more than 300 files are listed.
    if found["status"] not in ("ahead", "identical") or len(files) >= 300:
        return None
    return [name for file in files for name in (file["filename"], file.get("previous_filename")) if name]


def pull_request_url(repo: str, branch: str, token: str | None = None, get: Callable = _get_json) -> str:
    """The address of the pull request opened from this branch of `repo`."""
    head = f"{repo.partition('/')[0]}:{branch}"
    if found := get(f"/repos/{repo}/pulls?state=all&head={quote(head)}", token):
        # An open one first, else the newest: an older closed one may come from the same branch.
        best = min(found, key=lambda one: (one.get("state") != "open", -one.get("number", 0)))
        return best["html_url"]
    raise RuntimeError(f"GitHub shows no pull request from branch {branch}")


def attach(repo: str, number: int, name: str, body: str, token: str | None = None, send: Callable = _put_json) -> None:
    """Attach a Markdown document to a pull request. The same name again replaces it, so a retry adds no second one.

    The address is in public preview, so the caller must be ready for it to fail.
    """
    send(f"/repos/{repo}/pulls/{number}/artifacts/{quote(name)}", token, {"body": body})


def dispatch_resume(repo: str, token: str, run_id: str) -> None:
    """Ask `repo`'s workflow to carry this run on. Only the id is sent: the decision stays in the database."""
    path = f"/repos/{repo}/dispatches"
    request = _with_body("POST", path, {"event_type": "kulp-resume", "client_payload": {"run_id": run_id}})
    _send(path, token, request, lambda response: None)  # GitHub answers with nothing


def render_markdown(text: str, repo: str, token: str | None = None) -> str:
    """The HTML GitHub shows for a comment on `repo`. GitHub has already made it safe. Nothing is posted."""
    request = _with_body("POST", "/markdown", {"text": text, "mode": "gfm", "context": repo})

    def html(response) -> str:
        # What comes back goes on the review page as it is, so it must at least claim to be HTML.
        if response.headers.get_content_type() != "text/html":
            raise ValueError(f"the answer is {response.headers.get_content_type()}, not HTML")
        return response.read().decode()

    return _send("/markdown", token, request, html)

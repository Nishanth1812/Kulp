"""Read a GitHub issue over the REST API."""

import json
import re
import urllib.request
from collections.abc import Callable
from datetime import datetime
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


def _get_json(path: str, token: str | None):
    request = urllib.request.Request(
        f"{API}{path}?per_page=100",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "kulp"},
    )
    if token:
        # Unredirected, so urllib never copies the token to another address by itself.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with _opener.open(request, timeout=30) as response:
            return json.load(response)
    except OSError as error:  # covers HTTP errors, no network and timeouts
        raise RuntimeError(f"GitHub request {path} failed: {error}") from error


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
    # shortcut: first 100 comments only, read more pages when an issue needs them
    comments = get(f"{path}/comments", token)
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
    found = get(f"/repos/{repo}/compare/{base}...{quote(head)}", token)
    files = found.get("files", [])
    # Rewritten history compares from an older point, and no more than 300 files are listed.
    if found["status"] not in ("ahead", "identical") or len(files) >= 300:
        return None
    return [name for file in files for name in (file["filename"], file.get("previous_filename")) if name]

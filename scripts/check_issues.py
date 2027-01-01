"""Compare the issue reader with GitHub's GraphQL API on many real issues.

It needs the network and a GitHub token, so it is not part of the test suite:

    GITHUB_TOKEN=... uv run python scripts/check_issues.py

Only addresses and counts are printed, never issue text.
"""

import json
import os
import sys
import urllib.request
from collections import Counter
from collections.abc import Callable
from functools import cache, partial
from pathlib import Path

from kulp.services import github

LIST = Path(__file__).with_name("issues.txt")
QUERY = """query($owner: String!, $repo: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $repo) {
    issueOrPullRequest(number: $number) {
      __typename
      ... on Issue { title body comments(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes { body updatedAt } } }
    }
  }
}"""


def read_urls(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def graphql_view(owner: str, repo: str, number: int, token: str) -> dict | None:
    """What GitHub's other API says is there, comments and all. None means nothing is."""
    node, comments, after = None, [], None
    for _ in range(50):  # as many pages as the reader takes
        variables = {"owner": owner, "repo": repo, "number": number, "after": after}
        request = urllib.request.Request(
            f"{github.API}/graphql",
            data=json.dumps({"query": QUERY, "variables": variables}).encode(),
            headers={"Authorization": f"Bearer {token}", "User-Agent": "kulp"},
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            reply = json.load(response)
        errors = [e for e in reply.get("errors", []) if e.get("type") != "NOT_FOUND"]
        if errors:
            raise RuntimeError(f"GraphQL: {errors[0]['message']}")
        node = ((reply.get("data") or {}).get("repository") or {}).get("issueOrPullRequest")
        if not node or "comments" not in node:
            return node
        comments += node["comments"]["nodes"]
        page = node["comments"]["pageInfo"]
        if not page["hasNextPage"]:
            break
        after = page["endCursor"]
    return {**node, "comments": {"nodes": comments}}


def problems(node: dict | None, read: Callable) -> list[str]:
    """Differences between GitHub's view and the reader. `read(as_of=None)` reads the issue."""
    refusal = None
    if node is None:
        refusal = RuntimeError
    elif node["__typename"] == "PullRequest":
        refusal = ValueError
    try:
        issue = read()
    except Exception as error:  # every failure is a finding, so none may stop the run
        if refusal is None:
            return [f"read failed: {type(error).__name__}: {error}"]
        if isinstance(error, refusal):
            return []
        return [f"should have raised {refusal.__name__}, raised {type(error).__name__}"]
    if refusal:
        return [f"should have raised {refusal.__name__}"]

    found = []
    if issue["title"] != node["title"]:
        found.append("title differs")
    if issue["body"] != (node["body"] or ""):
        found.append("body differs")
    nodes = node["comments"]["nodes"]
    expected = [c["body"] or "" for c in nodes]
    if issue["comments"] != expected:
        found.append(f"comments differ: {len(issue['comments'])} read, {len(expected)} on GitHub")
    if nodes:  # cut in the middle of the discussion and check what is left
        cutoff = sorted(c["updatedAt"] for c in nodes)[len(nodes) // 2]
        kept = read(as_of=cutoff)["comments"]
        # All these times end in Z, so comparing them as text is a check independent of the reader's.
        expected = [c["body"] or "" for c in nodes if c["updatedAt"] < cutoff]
        if kept != expected:
            found.append(f"as_of kept {len(kept)} comments, expected {len(expected)}")
    return found


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("GITHUB_TOKEN is not set")
        return 2
    get = cache(github._get_json)  # the second read, with as_of, reuses the same answers
    kinds, comments, failures, long = Counter(), 0, [], 0
    urls = read_urls(LIST)
    for url in urls:
        try:
            owner, repo, number = github.parse_issue_url(url)
            node = graphql_view(owner, repo, number, token)
            found = problems(node, partial(github.fetch_issue, owner, repo, number, token, get=get))
        except Exception as error:
            node, found = None, [f"check failed: {type(error).__name__}: {error}"]
        kinds[node["__typename"] if node else "nothing there"] += 1
        if node and "comments" in node:
            comments += len(node["comments"]["nodes"])
            long += len(node["comments"]["nodes"]) > 100
        failures += [f"{url}: {problem}" for problem in found]
    print(f"{len(urls)} addresses: {dict(kinds)}")
    print(f"{comments} comments compared, {long} issues have more than one page of them")
    print("\n".join(failures) or "no differences")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())

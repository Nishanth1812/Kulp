"""Write to GitHub through GitHub's own MCP server, which gets only the five tools Kulp uses."""

import json
import os
from itertools import count

from mcp import StdioServerParameters

from kulp.sandbox.client import PASSED_VARS
from kulp.services.mcp_session import McpSession

IMAGE = "ghcr.io/github/github-mcp-server:v2.4.2"  # tests/fixtures/github_mcp_tools.json was listed from it
TOOLS = ("issue_read", "add_issue_comment", "create_branch", "push_files", "create_pull_request")


class GitHubError(RuntimeError):
    """A GitHub tool refused or failed."""


def server_process(token: str) -> StdioServerParameters:
    """The official image, limited to TOOLS. Use a fine-grained token for the one repository."""
    if not token:
        raise ValueError("posting needs a GitHub token: set GITHUB_TOKEN")
    env = {name: os.environ[name] for name in PASSED_VARS if name in os.environ}
    env["GITHUB_PERSONAL_ACCESS_TOKEN"] = token  # named in the arguments, its value only in the environment
    arguments = ["run", "-i", "--rm", "-e", "GITHUB_PERSONAL_ACCESS_TOKEN", "-e", f"GITHUB_TOOLS={','.join(TOOLS)}"]
    return StdioServerParameters(command="docker", args=[*arguments, IMAGE], env=env)


def _where(repo: str) -> dict:
    owner, name = repo.split("/", 1)  # ValueError if there is no owner
    return {"owner": owner, "repo": name}


class GitHub(McpSession):
    """`repo` is "owner/name" throughout.

    Replies are read in the form a client with a current protocol gets, which is not the plain list and `url`
    an older one would: the server swaps each tool's text for its structured form.
    """

    def __init__(self, target, poster: str | None = None):
        super().__init__(target)
        self.poster = (poster or os.environ.get("KULP_GITHUB_LOGIN", "")).strip() or None

    def _call(self, tool: str, **arguments) -> str:
        result, text = self._result(tool, arguments)
        if result.is_error:
            raise GitHubError(f"{tool}: {text}")
        return text

    def comments(self, repo: str, number: int) -> list[dict]:
        """Every comment on the issue, each with its `body` and `html_url`."""
        found: list[dict] = []
        for page in count(1):  # GitHub hands out 100 at most, and 30 unless asked
            arguments = {"method": "get_comments", "issue_number": number, "page": page, "perPage": 100}
            batch = json.loads(self._call("issue_read", **_where(repo), **arguments))["comments"]
            found += batch
            if len(batch) < 100:
                return found

    def comment(self, repo: str, number: int, body: str) -> str:
        """The new comment's address."""
        reply = self._call("add_issue_comment", **_where(repo), issue_number=number, body=body)
        return json.loads(reply)["html_url"]

    def create_branch(self, repo: str, branch: str) -> None:
        """From the default branch. A branch already there is fine: an earlier try made it."""
        try:
            self._call("create_branch", **_where(repo), branch=branch)
        except GitHubError as error:
            if "Reference already exists" not in str(error):
                raise

    def push_files(self, repo: str, branch: str, files: dict[str, str], message: str) -> None:
        listed = [{"path": path, "content": content} for path, content in files.items()]
        self._call("push_files", **_where(repo), branch=branch, files=listed, message=message)

    def open_pr(self, repo: str, title: str, body: str, head: str, base: str) -> str:
        """The pull request's address. Ready for review: a person approved it on the review page."""
        arguments = {"title": title, "body": body, "head": head, "base": base, "draft": False}
        return json.loads(self._call("create_pull_request", **_where(repo), **arguments))["html_url"]

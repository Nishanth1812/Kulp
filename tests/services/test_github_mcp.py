import json
from pathlib import Path

import pytest
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kulp.services.github_mcp import IMAGE, TOOLS, GitHub, GitHubError, server_process

# What the pinned image listed: argument names, the required ones, and what a pushed file holds.
REAL = json.loads(Path(__file__).parents[1].joinpath("fixtures", "github_mcp_tools.json").read_text("utf-8"))


class FakeGitHub:
    """A server with the real one's five tools, that remembers what it was asked.

    The replies are as a client with a current protocol gets them: the server swaps each tool's text for its
    structured form. The comments shape was read from the real image; the writes' from its source.
    """

    def __init__(self, comments=0, fails: dict[str, str] | None = None):
        self.calls, self.fails = [], fails or {}
        self.existing = [{"id": n, "body": f"comment {n}", "html_url": f"https://x/{n}"} for n in range(comments)]
        self.server = MCPServer("fake-github", log_level="CRITICAL")

        def record(tool, **arguments):
            self.calls.append((tool, {name: value for name, value in arguments.items() if value is not None}))
            if tool in self.fails:
                raise ToolError(self.fails[tool])

        @self.server.tool()
        def issue_read(method: str, owner: str, repo: str, issue_number: int, page: int = 1, perPage: int = 30) -> str:
            record("issue_read", method=method, owner=owner, repo=repo, issue_number=issue_number, page=page,
                   perPage=perPage)  # fmt: skip
            found = self.existing[(page - 1) * perPage : page * perPage]
            return json.dumps({"comments": found, "method": method})

        @self.server.tool()
        def add_issue_comment(owner: str, repo: str, issue_number: int, body: str) -> str:
            record("add_issue_comment", owner=owner, repo=repo, issue_number=issue_number, body=body)
            return json.dumps({"id": "1", "html_url": "https://github.com/o/r/issues/7#issuecomment-1"})

        @self.server.tool()
        def create_branch(owner: str, repo: str, branch: str, from_branch: str | None = None) -> str:
            record("create_branch", owner=owner, repo=repo, branch=branch, from_branch=from_branch)
            return json.dumps({"ref": f"refs/heads/{branch}"})

        @self.server.tool()
        def push_files(owner: str, repo: str, branch: str, files: list[dict], message: str) -> str:
            record("push_files", owner=owner, repo=repo, branch=branch, files=files, message=message)
            return json.dumps({"ref": f"refs/heads/{branch}"})

        @self.server.tool()
        def create_pull_request(
            owner: str, repo: str, title: str, head: str, base: str, body: str = "", draft: bool = False
        ) -> str:
            record("create_pull_request", owner=owner, repo=repo, title=title, head=head, base=base, body=body,
                   draft=draft)  # fmt: skip
            return json.dumps({"id": "2", "html_url": "https://github.com/o/r/pull/8"})


def everything(github):
    github.comments("o/r", 7)
    github.comment("o/r", 7, "hello")
    github.create_branch("o/r", "kulp/issue-7")
    github.push_files("o/r", "kulp/issue-7", {"a.py": "x = 1\n", "tests/test_a.py": ""}, "Fix it")
    github.open_draft_pr("o/r", "Fix it", "why", "kulp/issue-7", "main")


@pytest.mark.parametrize("count", [0, 3, 100, 230])
def test_every_page_of_comments_is_read(count):
    fake = FakeGitHub(comments=count)
    with GitHub(fake.server) as github:
        found = github.comments("o/r", 7)
    assert [c["id"] for c in found] == list(range(count))
    assert fake.calls[0][1] == {
        "method": "get_comments", "owner": "o", "repo": "r", "issue_number": 7, "page": 1, "perPage": 100
    }  # fmt: skip
    assert len(fake.calls) == count // 100 + 1


def test_a_comment_hands_back_its_address():
    fake = FakeGitHub()
    with GitHub(fake.server) as github:
        url = github.comment("o/r", 7, "hello")
    assert url == "https://github.com/o/r/issues/7#issuecomment-1"
    assert fake.calls == [("add_issue_comment", {"owner": "o", "repo": "r", "issue_number": 7, "body": "hello"})]


def test_draft_pr_is_always_draft():
    fake = FakeGitHub()
    with GitHub(fake.server) as github:
        url = github.open_draft_pr("o/r", "Fix it", "why", "kulp/issue-7", "main")
    tool, sent = fake.calls[0]
    assert url == "https://github.com/o/r/pull/8" and tool == "create_pull_request"
    assert sent["draft"] is True and (sent["head"], sent["base"], sent["body"]) == ("kulp/issue-7", "main", "why")


def test_files_are_pushed_with_their_whole_text():
    fake = FakeGitHub()
    with GitHub(fake.server) as github:
        github.push_files("o/r", "b", {"a.py": "x = 1\n"}, "Fix it")
    assert fake.calls[0][1]["files"] == [{"path": "a.py", "content": "x = 1\n"}]


def test_create_branch_already_exists_is_ok():
    fake = FakeGitHub(fails={"create_branch": "failed to create branch: 422 Reference already exists []"})
    with GitHub(fake.server) as github:
        github.create_branch("o/r", "kulp/issue-7")
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    "tool,call",
    [
        ("issue_read", lambda g: g.comments("o/r", 7)),
        ("add_issue_comment", lambda g: g.comment("o/r", 7, "x")),
        ("create_branch", lambda g: g.create_branch("o/r", "b")),
        ("push_files", lambda g: g.push_files("o/r", "b", {"a.py": ""}, "m")),
        ("create_pull_request", lambda g: g.open_draft_pr("o/r", "t", "b", "h", "main")),
    ],
)
def test_tool_error_raises(tool, call):
    fake = FakeGitHub(fails={tool: "404 Not Found"})
    with GitHub(fake.server) as github, pytest.raises(GitHubError, match=f"{tool}.*404 Not Found"):
        call(github)


@pytest.mark.parametrize("repo", ["just-a-name", ""])
def test_a_repository_without_an_owner_is_refused(repo):
    fake = FakeGitHub()
    with GitHub(fake.server) as github, pytest.raises(ValueError):
        github.comments(repo, 7)
    assert fake.calls == []


def test_every_call_fits_the_real_servers_arguments():
    fake = FakeGitHub()
    with GitHub(fake.server) as github:
        everything(github)
    assert {tool for tool, _ in fake.calls} == set(REAL["tools"]) == set(TOOLS)
    for tool, sent in fake.calls:
        real = REAL["tools"][tool]
        assert set(real["required"]) <= set(sent) <= set(real["arguments"]), tool
        for file in sent.get("files", []):
            assert sorted(file) == real["file_fields"]


def test_the_fixture_is_from_the_pinned_image():
    assert REAL["image"] == IMAGE


def test_the_server_gets_the_token_and_nothing_else(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "other-secret")
    monkeypatch.setenv("DOCKER_HOST", "tcp://docker:2375")
    params = server_process("github_pat_secret")
    assert params.command == "docker" and params.args[-1] == IMAGE and "--rm" in params.args
    assert not any("secret" in argument for argument in params.args)  # anyone can list a process's arguments
    assert f"GITHUB_TOOLS={','.join(TOOLS)}" in params.args
    assert params.env == {"GITHUB_PERSONAL_ACCESS_TOKEN": "github_pat_secret", "DOCKER_HOST": "tcp://docker:2375"}


def test_a_missing_token_is_refused():
    with pytest.raises(ValueError, match="token"):
        server_process("")

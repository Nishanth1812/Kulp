"""The sandbox as an MCP server with four tools. Run with `python -m kulp.sandbox.server`."""

import functools
import os
from collections.abc import Callable
from pathlib import Path

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from kulp.config import Settings
from kulp.models import InstallResult, RunResult, Workspace
from kulp.sandbox import docker

server = MCPServer("kulp-sandbox", log_level="WARNING")


def _workdir() -> Path:
    # Not Settings.from_env: the server must start without any model key.
    return Path(os.environ.get("KULP_WORKDIR") or Settings.model_fields["workdir"].default)


def _tool(function: Callable):
    """Register a tool that reports why it failed.

    The library hides the text of any error it did not expect. Here the only
    caller is our own client, which needs that text.
    """

    @functools.wraps(function)
    def report(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception as error:
            raise ToolError(f"{type(error).__name__}: {error}") from error

    return server.tool()(report)


@_tool
def checkout_commit(repo_url: str, commit: str) -> Workspace:
    """Put one commit of a repository in its own folder."""
    return docker.checkout(repo_url, commit, _workdir())


@_tool
def install_project(workspace_id: str, cap_date: str | None = None) -> InstallResult:
    """Install a checkout in a container and keep the result as an image. With cap_date, as of that day."""
    return docker.install(workspace_id, _workdir(), cap_date)


@_tool
def run_test(workspace_id: str, path: str, code: str | None = None, timeout_s: int = 300) -> RunResult:
    """Run pytest on a path with no network. With code, write that test file first."""
    return docker.run_test(workspace_id, path, code, _workdir(), timeout_s)


@_tool
def remove_workspace(workspace_id: str) -> bool:
    """Delete one checkout and its image."""
    docker.remove(workspace_id, _workdir())
    return True


if __name__ == "__main__":
    server.run()  # over stdin and stdout

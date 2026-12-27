"""Call the sandbox server from ordinary (not async) code."""

import os
import sys
from contextlib import ExitStack, suppress
from pathlib import Path

from anyio.from_thread import start_blocking_portal
from mcp import Client, StdioServerParameters

from kulp.models import InstallResult, RunResult, Workspace

DOCKER_VARS = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG")


class SandboxError(RuntimeError):
    """A sandbox tool refused or failed."""


def server_process(workdir: Path) -> StdioServerParameters:
    """How to start the server as its own process.

    The MCP library passes on only basic variables such as PATH, so the server,
    and everything it starts, never sees a model key or a GitHub token.
    """
    env = {name: os.environ[name] for name in DOCKER_VARS if name in os.environ}
    env["KULP_WORKDIR"] = str(workdir)
    env["GIT_TERMINAL_PROMPT"] = "0"  # fail, rather than wait for a password nobody will type
    return StdioServerParameters(command=sys.executable, args=["-m", "kulp.sandbox.server"], env=env)


class Sandbox:
    """One session with the sandbox server, held open for a whole run.

    `target` is a `server_process(...)`, or the server object itself in tests.
    """

    def __init__(self, target):
        self.target = target

    def __enter__(self):
        self._open = ExitStack()
        try:
            self._portal = self._open.enter_context(start_blocking_portal())
            client = self._portal.wrap_async_context_manager(Client(self.target))
            self._client = self._open.enter_context(client)
            self._workspaces: set[str] = set()
        except BaseException:
            self._open.close()
            raise
        return self

    def __exit__(self, *exc):
        try:
            for workspace_id in list(self._workspaces):  # otherwise each run leaves a checkout and an image
                with suppress(Exception):  # failing to tidy must not replace the answer or the real error
                    self.remove(workspace_id)
        finally:
            self._open.close()  # closes cleanly, so an error from the caller's block passes through unchanged

    def _call(self, tool: str, **arguments) -> dict:
        result = self._portal.call(self._client.call_tool, tool, arguments)
        if result.is_error:
            raise SandboxError(" ".join(part.text for part in result.content if part.type == "text"))
        return result.structured_content

    def tool_names(self) -> list[str]:
        return [tool.name for tool in self._portal.call(self._client.list_tools).tools]

    def checkout(self, repo_url: str, commit: str) -> Workspace:
        workspace = Workspace(**self._call("checkout_commit", repo_url=repo_url, commit=commit))
        self._workspaces.add(workspace.id)
        return workspace

    def install(self, workspace_id: str, cap_date: str | None = None) -> InstallResult:
        return InstallResult(**self._call("install_project", workspace_id=workspace_id, cap_date=cap_date))

    def remove(self, workspace_id: str) -> None:
        self._call("remove_workspace", workspace_id=workspace_id)
        self._workspaces.discard(workspace_id)

    def run_test(
        self, workspace_id: str, path: str, code: str | None = None, timeout_s: int = 300
    ) -> RunResult:
        arguments = {"workspace_id": workspace_id, "path": path, "code": code, "timeout_s": timeout_s}
        return RunResult(**self._call("run_test", **arguments))

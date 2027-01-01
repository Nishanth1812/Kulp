"""Call the sandbox server from ordinary (not async) code."""

import os
import sys
from contextlib import suppress
from pathlib import Path

from mcp import StdioServerParameters

from kulp.models import InstallResult, RunResult, Workspace
from kulp.services.mcp_session import McpSession

# What the server needs to reach Docker and, behind a proxy, the internet. Never a key or a token.
PASSED_VARS = (
    "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "SSL_CERT_FILE",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy",
)  # fmt: skip


class SandboxError(RuntimeError):
    """A sandbox tool refused or failed."""


def server_process(workdir: Path) -> StdioServerParameters:
    """How to start the server as its own process.

    The MCP library passes on only basic variables such as PATH, so the server,
    and everything it starts, never sees a model key or a GitHub token.
    """
    env = {name: os.environ[name] for name in PASSED_VARS if name in os.environ}
    env["KULP_WORKDIR"] = str(workdir)
    env["GIT_TERMINAL_PROMPT"] = "0"  # fail, rather than wait for a password nobody will type
    return StdioServerParameters(command=sys.executable, args=["-m", "kulp.sandbox.server"], env=env)


class Sandbox(McpSession):
    """One session with the sandbox server, held open for a whole run.

    `target` is a `server_process(...)`, or the server object itself in tests.
    """

    def __enter__(self):
        self._workspaces: set[str] = set()
        return super().__enter__()

    def __exit__(self, *exc):
        try:
            for workspace_id in list(self._workspaces):  # otherwise each run leaves a checkout and an image
                with suppress(Exception):  # failing to tidy must not replace the answer or the real error
                    self.remove(workspace_id)
        finally:
            super().__exit__(*exc)

    def _call(self, tool: str, **arguments) -> dict:
        result, text = self._result(tool, arguments)
        if result.is_error:
            raise SandboxError(text)
        return result.structured_content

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

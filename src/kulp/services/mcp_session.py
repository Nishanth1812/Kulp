"""One session with an MCP server, used from ordinary (not async) code."""

from contextlib import ExitStack

from anyio.from_thread import start_blocking_portal
from mcp import Client


class McpSession:
    """`target` is how to start the server, or the server object itself in tests."""

    def __init__(self, target, read_timeout_seconds: float | None = 3_600):
        self.target = target
        self._read_timeout_seconds = read_timeout_seconds

    def __enter__(self):
        self._open = ExitStack()
        try:
            self._portal = self._open.enter_context(start_blocking_portal())
            client = self._portal.wrap_async_context_manager(
                Client(self.target, read_timeout_seconds=self._read_timeout_seconds)
            )
            self._client = self._open.enter_context(client)
        except BaseException:
            self._open.close()
            raise
        return self

    def __exit__(self, *exc):
        self._open.close()  # closes cleanly, so an error from the caller's block passes through unchanged

    def tool_names(self) -> list[str]:
        return [tool.name for tool in self._portal.call(self._client.list_tools).tools]

    def _result(self, tool: str, arguments: dict) -> tuple[object, str]:
        """The server's reply, and its text."""
        result = self._portal.call(self._client.call_tool, tool, arguments)
        return result, " ".join(part.text for part in result.content if part.type == "text")

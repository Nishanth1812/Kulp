"""Stand-ins shared by the tests."""


class FakeLLM:
    """Answers with the given replies in order and remembers what it was asked."""

    def __init__(self, replies: list[str]):
        self.replies, self.calls, self.prompts = list(replies), 0, []

    def complete(self, system: str, user: str, name: str, temperature: float = 0.0) -> str:
        self.calls += 1
        self.prompts.append(user)
        return self.replies.pop(0)

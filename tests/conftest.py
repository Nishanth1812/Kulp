import os

import pytest

from tests.fixtures import fakes

# Tests must never send traces anywhere, whatever is set on this machine.
os.environ["LANGFUSE_TRACING_ENABLED"] = "false"
for _gone in (
    "DATABASE_URL",
    "DATABASE_URL_UNPOOLED",
    "GITHUB_TOKEN",
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
):
    os.environ.pop(_gone, None)


@pytest.fixture
def make_repo(tmp_path):
    return lambda commits: fakes.make_repo(tmp_path / "repo", commits)

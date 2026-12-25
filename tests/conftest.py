import os

import pytest

from tests.fixtures import fakes

# Tests must never send traces anywhere, whatever is set on this machine.
os.environ["LANGFUSE_TRACING_ENABLED"] = "false"


@pytest.fixture
def make_repo(tmp_path):
    return lambda commits: fakes.make_repo(tmp_path / "repo", commits)

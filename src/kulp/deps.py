"""What the steps of a run need from outside, passed in so tests can replace it."""

from collections.abc import Callable
from dataclasses import dataclass

from kulp.config import Settings
from kulp.sandbox.client import Sandbox
from kulp.services.llm import LLM
from kulp.services.store import Store


@dataclass
class Deps:
    llm: LLM
    sandbox: Sandbox
    settings: Settings
    fetch_issue: Callable
    store: Store | None = None  # without one there is nobody to ask, and a run ends with its answer
    github: Callable | None = None  # opens a GitHub client; only posting needs it and those below
    default_branch: Callable | None = None
    changed_files: Callable | None = None
    pull_request_url: Callable | None = None
    attach: Callable | None = None

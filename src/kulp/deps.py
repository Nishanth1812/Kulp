"""What the steps of a run need from outside, passed in so tests can replace it."""

from collections.abc import Callable
from dataclasses import dataclass

from kulp.config import Settings
from kulp.sandbox.client import Sandbox
from kulp.services.llm import LLM


@dataclass
class Deps:
    llm: LLM
    sandbox: Sandbox
    settings: Settings
    fetch_issue: Callable

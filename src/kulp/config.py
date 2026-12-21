"""Settings read from environment variables, checked once at start-up."""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

Provider = Literal["groq", "openrouter", "gemini"]

# All three accept OpenAI-style requests, so a base URL and a key are the only differences.
PROVIDERS: dict[str, tuple[str, str]] = {  # base URL, key variable
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "GEMINI_API_KEY"),
}

# Settings that have a default: field name -> environment variable
OPTIONAL = {
    "workdir": "KULP_WORKDIR",
    "context_chars": "KULP_CONTEXT_CHARS",
    "attempts": "KULP_ATTEMPTS",
    "github_token": "GITHUB_TOKEN",
    "database_url": "DATABASE_URL",
}


class Settings(BaseModel):
    provider: Provider
    model: str
    llm_api_key: str = Field(repr=False)  # repr=False keeps secrets out of logs and tracebacks
    workdir: Path = Path.home() / ".cache" / "kulp"
    repeats: int = 3  # test runs per commit when bisecting
    context_chars: int = Field(12_000, ge=1)  # largest prompt sent to the model
    attempts: int = Field(8, ge=1)  # model samples per step
    github_token: str | None = Field(None, repr=False)
    database_url: str | None = Field(None, repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        def need(name: str) -> str:
            value = env.get(name)
            if not value:
                raise ValueError(f"{name} is not set")
            return value

        provider = need("KULP_PROVIDER")
        if provider not in PROVIDERS:
            raise ValueError(f"KULP_PROVIDER must be one of: {', '.join(PROVIDERS)}")
        # A blank line in .env means "use the default".
        optional = {field: env[name] for field, name in OPTIONAL.items() if env.get(name)}
        return cls(
            provider=provider,
            model=need("KULP_MODEL"),
            llm_api_key=need(PROVIDERS[provider][1]),
            **optional,
        )

# Kulp

Turns a GitHub issue about a Python project into a failing test. Finding the commit that broke it, proposing a fix and posting it after your approval are not built yet.

## Setup

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker (running).

```
uv sync --extra agent
```

Copy `.env.example` to `.env` and set `KULP_PROVIDER` (`groq`, `openrouter` or `gemini`), `KULP_MODEL` and that provider's API key. Do not commit `.env`.

## Run

```
uv run --env-file .env kulp run https://github.com/OWNER/REPO/issues/123
```

Add `--ref SHA` to reproduce against an older commit, for example one from before the bug was fixed.

| Exit code | Meaning |
|---|---|
| 0 | Reproduced; the failing test is printed |
| 2 | Could not reproduce |
| 1 | Something went wrong; the message says what |

A run can take several minutes and prints nothing until it ends.

The issue text and parts of the project's code are sent to your model provider, and traces go to Langfuse if you set its keys. The project's code runs only inside Docker.

## Documentation

[docs/](docs/README.md) explains how it works.

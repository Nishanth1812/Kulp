![Kulp. Find the commit that broke it.](docs/images/banner.svg)

# Kulp

[Website](https://nishanth1812.github.io/Kulp/) &middot; [Brand guide](docs/brand/README.md)

Turns a GitHub issue about a Python project into a failing test, finds the commit that broke it, or says it is not sure, and proposes a fix that it has run. After you approve, it posts a comment and can open a draft pull request with the evidence attached: every commit it tested, the test output before and after, and which model wrote what.

## Setup

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker (running).

```
uv sync --extra agent
```

Copy `.env.example` to `.env` and set `KULP_PROVIDER` (`groq`, `openrouter` or `gemini`), `KULP_MODEL` and that provider's API key. Do not commit `.env`.

Optional: to keep runs for approval, set `DATABASE_URL` to a Postgres database and create the tables once. `run` then ends by saving the run and printing its id.

```
uv run --env-file .env kulp db-setup
```

## Run

```
uv run --env-file .env kulp run https://github.com/OWNER/REPO/issues/123
```

Add `--ref SHA` to reproduce against an older commit, for example one from before the bug was fixed.

| Exit code | Meaning |
|---|---|
| 0 | The commit that broke it was found; it, the failing test, why, and a fix if one passed are printed |
| 2 | No answer: could not reproduce, or reproduced but not sure of the commit. The test is printed, and a suspect if one could not be confirmed |
| 1 | Something went wrong; the message says what |

To decide about a saved run, set `KULP_WEB_PASSWORD`, `KULP_SECRET_KEY` and `GITHUB_TOKEN` (see `.env.example`) and start the review page, then open the address `run` printed:

```
uv run --env-file .env kulp serve
```

![The review page: the commits tested, with the one that broke it marked, why, the fix and the checks](docs/images/review-page.png)

Approving posts to GitHub by itself; `kulp resume <run-id>` does the same by hand. Nothing is posted without your approval.

A run can take a long time: finding the commit installs and tests many old commits, and each takes a minute or two on a laptop. Progress is printed as it goes, to stderr, so stdout holds only the answer. Every checkout and its image are removed by the time the run ends; the environments of installed packages (`kulp-env` images) are kept for next time.

The issue text and parts of the project's code are sent to your model provider, and traces go to Langfuse if you set its keys. The project's code runs only inside Docker.

## Documentation

[docs/](docs/README.md) explains how it works.

# Architecture

This page describes the design. The table under "Folders" says what exists today.

## The idea

A cheap model should do nearly as well as an expensive one. So the program does the thinking it can do reliably, and the model is asked only small questions whose answers code can check. Running the test decides whether something is true, not the model's opinion.

## The flow

```mermaid
flowchart TD
    A[GitHub issue URL] --> B[intake: read the issue]
    B --> C[reproduce: write and check a test]
    C -->|no failing test| X[stop: could not reproduce]
    C --> D[culprit: find the breaking commit]
    D --> E[fix: write and test a fix]
    E --> F[approve: wait for a person]
    F -->|rejected| Y[stop: nothing posted]
    F -->|approved| G[post: comment or pull request]
    D -->|not sure| F
```

`intake` through `post` are all wired in [graph.py](../src/kulp/graph.py); the approval page is in [src/kulp/web/](../src/kulp/web/).

## Run state

Each step receives one `RunState` (in [models.py](../src/kulp/models.py)) and returns the fields it filled in. It is the only thing passed between steps, so it is also what gets saved when a run pauses for approval.

| Filled by | Fields |
|---|---|
| Start | `run_id`, `issue_url`, `ref` |
| intake | `report`, `repo_url`, `repo_dir`, `head_sha` |
| reproduce | `status`, `reason`, `test`, `head_run`, `candidates`, `candidate_runs` |
| culprit | `status`, `reason`, `culprit`, `good_sha`, `suspect` |
| explain_fix | `explanation`, `fix`, `test_after`, `suite_note` |
| publish_review / approve | `comment`, then `decision` after a maintainer acts |
| post | `posted_url` |

## Folders

| Folder or file | Holds | Exists |
|---|---|---|
| `src/kulp/config.py` | Settings from environment variables | yes |
| `src/kulp/models.py` | The data types | yes |
| `src/kulp/services/` | Calls to the outside world: model, GitHub, git, database | GitHub, model and git history |
| `src/kulp/sandbox/` | Running code in Docker, served over MCP | yes |
| `src/kulp/analysis/` | Decisions made in code: extracting facts, checking tests, bisecting | extracting facts, building context, checking tests, finding the culprit commit |
| `src/kulp/nodes/` | One file per graph step | intake through post |
| `src/kulp/graph.py`, `cli.py` | The wiring and the command line | yes |
| `src/kulp/web/` | The approval page | yes |
| `tests/` | Mirrors `src/kulp/` | yes |
| `.github/workflows/ci.yml` | Runs the tests on pushes, tags and pull requests | yes |
| `scripts/`, `.github/workflows/live.yml` | Checks the issue reader against real GitHub issues | yes |

## What is trusted

| Untrusted | Why | How it is contained |
|---|---|---|
| Issue text | Anyone can write an issue, including instructions aimed at the model | Treated as data; values are kept only if code can check them |
| The target repository's code during tests | It runs when tests run | Runs only in a Docker container with no secrets, and no network during tests |
| Host git and file I/O | Checkout, bisect helpers and patching use git on the machine | `GIT_SETTINGS` disable hooks; LFS smudge is off. Only install and test run in Docker |
| Model output | It can be wrong or manipulated | Checked by code, then run only in the sandbox |

Secrets come from environment variables and never enter a sandbox container. See [the sandbox](how-it-works/1-reproduce.md#the-sandbox) for the protections and their limits. Installing a project does have network access.

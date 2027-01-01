![Kulp. Find the commit that broke it.](docs/images/banner.svg)

# Kulp

[Website](https://nishanth1812.github.io/Kulp/) &middot; [Brand guide](docs/brand/README.md)

Turns a GitHub issue about a Python project into a failing test, finds the commit that broke it, or says it is not sure, and proposes a fix that it has run. After you approve, it posts a comment and can open a pull request with the evidence attached: every commit it tested, the test output before and after, and which model wrote what.

## Results

**Provisional: none of the 24 benchmark cases has been checked by hand yet.** Each case is a real regression from a popular Python project. Every system ran once on each, with free models: `nemotron-3.5-super-vl` (strong) and `lfm-3-1.7b` (weak).

| System | Model | Reproduced | Wrong reproduction | Right commit | Wrong commit |
|---|---|---|---|---|---|
| **Kulp** | strong | 83% | 8% | 33% | 0% |
| **Kulp** | weak | 58% | 17% | 25% | 8% |
| The model alone, without Kulp | strong | 46% | 54% | - | - |
| The model alone, without Kulp | weak | 42% | 50% | - | - |
| Plain `git bisect` | strong | - | - | 62% | 0% |
| Plain `git bisect` | weak | - | - | 46% | 4% |
| The model ranking commit diffs | strong | - | - | 54% | 12% |
| The model ranking commit diffs | weak | - | - | 33% | 21% |

Of the commits that do not install today, Kulp installed 56% (strong) and 64% (weak) with the packages of their date. Cost per issue: $0.00, which is what free-tier models cost and not a measured bill.

**Weak against strong.** The target was a weak model within 10 points of a strong one, with no more wrong commits. It is met on the right commit (-8 points) and missed on reproduction (-25) and wrong commits (+8). With Kulp the weak model still reproduces more than the strong model alone.

**Why Kulp did not name the commit**, out of 24 cases:

| Cause | Strong | Weak |
|---|---|---|
| No test that reproduces the bug | 2 | 6 |
| The suspect could not be undone, as later changes conflict | 5 | 4 |
| The test did not pass with the suspect undone | 3 | 2 |
| No release where the test passes | 6 | 4 |
| Named another commit | 0 | 2 |

**Read these with care:**

- With 24 cases, 10 points is two or three cases.
- Kulp names only a commit it can undo. On 12 cases the benchmark could not undo it either, so Kulp can hardly score there. On the other 12 it is one case ahead of plain `git bisect`, with no wrong answer.
- Plain `git bisect` and the diff ranking are given Kulp's test, so neither works without Kulp.
- The models may have seen these public projects in training, and Kulp's installer was improved after it failed on some of them.
- There is no SWT-bench number yet.

[How the numbers were made](docs/how-it-works/5-benchmark.md).

## Setup

You need Python 3.12, [uv](https://docs.astral.sh/uv/), Git and Docker (running).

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

The issue text and parts of the project's code are sent to your model provider, and traces go to Langfuse if you set its keys. The project is installed and tested only inside Docker; git reads and checks it out on your machine, with hooks switched off.

## Documentation

[docs/](docs/README.md) explains how it works.

## Develop

```
uv sync --extra agent --locked
uv run pytest -q
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

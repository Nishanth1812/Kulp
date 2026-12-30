# Phase 5: Prove it works

**Goal:** real numbers, including how close a weak model gets to a strong one.

**Built so far:** the collector and checker for KulpBench, the set of known regressions. The baselines, the benchmark runner and the results are still to come.

## What a case is

One merged fix for a regression (something that used to work and then broke). Each case holds:

| Field | Meaning |
|---|---|
| `head_sha` | The last commit before the fix. This is the broken code every system starts from. |
| `fix_sha` | The commit that fixed it. |
| `culprit_sha` | The commit that broke it: the answer. |
| `test` | The test the fix added. No system ever sees it. |
| `as_of` | When the fix's pull request was opened. Comments written from then on are hidden. |
| `verified_by_hand` | A person has read the culprit's diff and agrees. Only these cases are used. |

## How a candidate becomes a case

[bench/collect.py](../../bench/collect.py) has two steps, and neither asks a model.

```mermaid
flowchart TD
    A[find: merged pull requests that close an issue] --> B{Does the issue say it used to work, and does the fix touch a test?}
    B -->|no| X[dropped]
    B -->|yes| C[build: check out the fix in the sandbox]
    C --> D{A new test fails before the fix and passes with it?}
    D -->|no| R[refused, with the reason]
    D -->|yes| E[find an older release where it passes, then binary search]
    E --> F{Culprit confirmed from three sides?}
    F -->|no| R
    F -->|yes| G{Does the issue already name the answer?}
    G -->|yes| R
    G -->|no| H[kept, waiting for a person to check it]
```

"Used to work" is read from the issue's words ("regression in", "no longer", "since 2.0"). A pull request that only says it adds a regression test does not count.

The search and the confirmation are the same code Kulp uses in [Phase 2](2-find-culprit.md). Only the test differs: the fix's own test, not one Kulp wrote.

Each test the fix added or changed is tried on its own, up to four. A fix often adds a test for something that never worked beside the one for what broke, and together they would pass on no older release.

The rest of the test file is cut away, along with imports only the cut tests used. Otherwise a name that older code does not have stops the whole file from loading.

## Keeping the answer out

A case is worth nothing if the issue gives the answer away.

- Comments written or edited after the fix's pull request was opened are never read.
- A case is refused if the issue names the breaking commit or the fix, by hash or pull request number.
- Issues already used to tune Kulp (the ones in `evals/`) are left out.

## What Kulp is compared against

[bench/baselines.py](../../bench/baselines.py) holds three simpler ways to do the job. Each answers on the same cases.

| System | What it does | What the gap to Kulp shows |
|---|---|---|
| `plain_bisect` | `git bisect` with Kulp's own test, installing every commit with today's packages | What dating the packages adds |
| `llm_rank` | Runs no test. The model shortlists commits by title and files changed, then compares the diffs of the last 10 | What running a test adds |
| `bare` | Asks the model once for a test from the issue text, with no code, no checks and no retry | What everything around the model adds |

`plain_bisect` and `llm_rank` start from the same known good release Kulp found. Where Kulp found none, they have nothing to search and that is recorded.

## Running it

```bash
GITHUB_TOKEN=... uv run python -m bench.collect find candidates.jsonl pallets/click pallets/flask
uv run python -m bench.collect build candidates.jsonl bench/kulpbench.jsonl
```

`find` only reads GitHub. `build` needs Docker and no token. Refused candidates go to `bench/kulpbench.rejected.jsonl` with the reason. An outage is not a refusal: nothing is written, and the next run tries that candidate again.

## First run

114 candidates from 15 projects gave 3 cases, far short of the 30 to 50 planned. The cases are in `bench/kulpbench.jsonl` and none is checked by hand yet. Every refusal and its reason is in `bench/kulpbench.rejected.jsonl`.

Most common reasons, counted once for each test tried:

| Tests refused | Reason |
|---|---|
| 69 | The test cannot be judged on the code before the fix |
| 55 | The test passes on no earlier release tried |
| 29 | The test already passes before the fix |

## Limits

- Whether a case is right depends partly on the code being measured, since the same search confirms it. This is why a person checks each one, and why some cases the search failed on are to be labelled by hand.
- A project whose tests need a package the sandbox does not install cannot give a case. It reads `pyproject.toml` and the usual `requirements` files, not `tox.ini`, `noxfile.py` or Poetry's own lists.
- Only the newest 300 merged fixes of each project are searched.
- The bug title and body are read as they are today. Edits made after the fix are only caught if they name a commit or pull request.
- The sandbox installer was improved after the first run showed it failing on some of these projects (`requests`, `attrs`, `arrow`). That was Kulp being changed by looking at benchmark projects, so results on them may flatter it a little.

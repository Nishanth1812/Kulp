# Phase 2 run on real regressions

Run on 2026-12-27, on the code as reviewed.

| | Model (OpenRouter, free tier) |
|---|---|
| Weak | `liquid/lfm-3-1.7b:free` (1.7B parameters) |
| Strong | `nvidia/nemotron-3.5-super-vl:free` (120B, 12B active) |

**How the right answers were found.** Without Kulp's code: one hand-written reproducer per issue and a plain `git bisect run` in a container with no network. The culprit had to fail, its parent pass, and the commit match the issue.

**Run it again:** `uv run --env-file .env python evals/run_phase2.py <model>`. The cases are in [phase2.json](phase2.json). It needs Docker, and continues where it stopped.

## Results

"Suspect" counts as not sure: Kulp said it could not confirm, and named the commit. Every suspect below is the correct commit.

| Issue | Weak | Strong |
|---|---|---|
| [pyparsing#695](https://github.com/pyparsing/pyparsing/issues/695) | right (6 min) | right (8 min) |
| [pyparsing#618](https://github.com/pyparsing/pyparsing/issues/618) | suspect (5 min) | suspect (4 min) |
| [pyparsing#504](https://github.com/pyparsing/pyparsing/issues/504) | suspect (14 min) | no failing test |
| [pyparsing#548](https://github.com/pyparsing/pyparsing/issues/548) | no failing test | right (8 min) |
| [sqlparse#826](https://github.com/andialbrecht/sqlparse/issues/826) | right (6 min) | right (9 min) |
| [click#1980](https://github.com/pallets/click/issues/1980) | suspect (16 min) | suspect (22 min) |
| [marshmallow#2915](https://github.com/marshmallow-code/marshmallow/issues/2915) | right (4 min) | right (3 min) |
| **Right / wrong / not sure** | **3 / 0 / 4** | **4 / 0 / 3** |

Between them the two models got four of the seven right, and every one of the seven was named correctly by at least one of them.

## Why three stay unconfirmed

To confirm a commit, Kulp undoes it on the latest code and the test must pass. On pyparsing#618, pyparsing#504 and click#1980 later work is built on the commit, so it cannot be taken out cleanly.

## What the runs and two reviews changed

| Problem | Effect | Change |
|---|---|---|
| Release tags such as `pyparsing_3.0.9` were not recognised | No older release to start from | A name may come before the version number |
| `uv` asks for `setuptools` 40.8 (2019) to build a `setup.py` project, and the date cap hid it | No release from before 2019 could be installed | Packages are never older than April 2020 |
| A clean revert often conflicts, mostly in the changelog | Correct commits were found, then rejected | On a clash the later text is kept and the rest undone |
| The weak model wrote tests that fail on every version | No release passed them | A test that also fails on the reporter's working version is set aside |
| Two earlier ways of forcing a revert through | Each named a wrong commit in a history built to catch it | Removed |

An earlier run scored 4 (weak) and 5 (strong) right. Three of those answers came from the two forced reverts, so they are not counted on any more.

## Limits of this run

- Seven cases, four of them from one project, all pure Python.
- One run per case and model. A model's test differs from run to run.
- Both models ran at once, so times are not from an idle machine.
- Zero wrong answers in 14 runs does not show that a wrong answer is impossible. A commit that is redone later in a different way could still be named.

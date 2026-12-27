# Phase 2 run on real regressions

Run on 2026-12-26 and 2026-12-27.

| | Model (OpenRouter, free tier) |
|---|---|
| Weak | `liquid/lfm-3-1.7b:free` (1.7B parameters) |
| Strong | `nvidia/nemotron-3.5-super-vl:free` (120B, 12B active) |

**How the right answers were found.** Without Kulp's code: one hand-written reproducer per issue and a plain `git bisect run` in a container with no network. The culprit had to fail, its parent pass, and the commit match the issue.

**Run it again:** `uv run --env-file .env python evals/run_phase2.py <model>`. The cases are in [phase2.json](phase2.json). It needs Docker, and continues where it stopped.

## Results

| Issue | Weak | Strong |
|---|---|---|
| [pyparsing#695](https://github.com/pyparsing/pyparsing/issues/695) | right (7 min) | right (7 min) |
| [pyparsing#618](https://github.com/pyparsing/pyparsing/issues/618) | right (6 min) | right (6 min) |
| [pyparsing#504](https://github.com/pyparsing/pyparsing/issues/504) | right (10 min) | not sure: no failing test |
| [pyparsing#548](https://github.com/pyparsing/pyparsing/issues/548) | not sure: no failing test | right (16 min) |
| [sqlparse#826](https://github.com/andialbrecht/sqlparse/issues/826) | not sure: faulty test | right (10 min) |
| [click#1980](https://github.com/pallets/click/issues/1980) | not sure: faulty test | not sure: cannot be undone |
| [marshmallow#2915](https://github.com/marshmallow-code/marshmallow/issues/2915) | right (8 min) | right (5 min) |
| **Total** | **4 right, 0 wrong, 3 not sure** | **5 right, 0 wrong, 2 not sure** |

Between them the two models solved six of the seven.

## What the run found, and the changes

| Problem | Effect | Change |
|---|---|---|
| Release tags such as `pyparsing_3.0.9` were not recognised | No older release to start from | A name may come before the version number |
| A clean revert often conflicts, mostly in the changelog | The correct commit was found, then rejected. Six of the first seven answers were "not sure" | Two approximate ways to undo it; the test must pass on one |
| `uv` asks for `setuptools` 40.8 (2019) to build a `setup.py` project, and the date cap hid it | No release from before 2019 could be installed | Packages are never older than April 2020 |

Each change has a unit test.

## Still "not sure", and why

- **The weak model's faulty tests (sqlparse#826, click#1980).** One test converts a value twice by itself and so always fails. The other checks extra details that no release satisfies. Kulp accepted both, because they fail today. No release passes them, so the answer is "not sure". On sqlparse#826 the reporter named a working version, and a test that fails there could be thrown out at once.
- **No usable test (pyparsing#504 strong, pyparsing#548 weak).** All 8 attempts were rejected. The two models failed on different issues.
- **click#1980, strong model.** The search found the right commit, which fails and whose parent passes. Too much was built on it during the following year: both ways of undoing it give code that crashes. The third check cannot be made.

## Limits of this run

- Seven cases, four of them from one project, all pure Python.
- One run per case and model. A model's test differs from run to run.
- The strong model's pyparsing#548 answer is from the first run. The other answers are from the rerun after the revert change.
- The install change was made after the weak model's run had finished, and while the strong model was on click#1980. The weak model's three "not sure" cases were not run again.
- Time per case was not measured on an idle machine: both models ran at once.

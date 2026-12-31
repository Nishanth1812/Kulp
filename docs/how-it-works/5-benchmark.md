# Phase 5: Prove it works

**Goal:** real numbers, including how close a weak model gets to a strong one.

**Built:** the collector and checker for KulpBench (the set of known regressions), three baselines, the runner, the report and the SWT-bench predictions.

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

## Cases the search could only suspect

A search can find a commit where the test flips and still be unable to confirm it: undoing that commit on the latest code conflicts, or does not bring the pass back. These are the failures the plan says to label by hand, so they are kept, marked `"confirmed": false`, and only the hand check holds them.

One kind is refused outright. If the suspect changes only documents, such as a README, it cannot have broken anything. The test flipped because packages are picked by the commit's date and a dependency changed between the two. One `requests` case was removed for this, and Kulp itself no longer names such a commit as a suspect.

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

## Running the systems

[bench/run.py](../../bench/run.py) runs one system over the cases and adds a line for each to a results file.

```bash
uv run python -m bench.run kulp bench/results/kulpbench.jsonl --max-cost 0
uv run python -m bench.run plain_bisect bench/results/kulpbench.jsonl --max-cost 0
uv run python -m bench.run llm_rank bench/results/kulpbench.jsonl --max-cost 0
uv run python -m bench.run bare bench/results/kulpbench.jsonl --max-cost 0
```

The model is the one in the settings, so the same commands with another model add its lines beside the first. `kulp` goes first: the two git baselines start from its test and its good release. Without `--unverified`, only hand-checked cases are run.

**Scoring.** A test counts as a reproduction only if it fails on every run before the fix and passes on every run with it, installed as of that day. Every system is scored this way, whatever it claims.

**Stopping and resuming.** A finished case is never run again, so a stopped run carries on where it left off. An outage or a rate limit is written as such, not as an answer, and is tried again. Three in a row stop the run.

**Money.** `--max-cost` is required. A free model costs nothing. For a paid one the cost is read from Langfuse, and the run stops if it cannot be read.

**Build recovery.** For each commit Kulp installed as of its date, the runner also tries to install it with today's packages.

## SWT-bench

[bench/swt.py](../../bench/swt.py) writes Kulp's test for each instance of SWE-bench Lite whose project uses pytest, as a patch the [SWT-bench harness](https://github.com/logic-star-ai/swt-bench) can score. It takes only free models.

```bash
uv run python -m bench.swt bench/results/swt-predictions.jsonl --limit 3
```

The harness needs a large Linux machine (its README asks for 8 CPUs, 16 GB of memory and 120 GB of disk).

## The numbers

[bench/report.py](../../bench/report.py) turns a results file into the tables, and nothing else goes into them.

```bash
uv run python -m bench.report bench/results/kulpbench.jsonl --weak <provider:model> --strong <provider:model>
```

| Number | Meaning |
|---|---|
| Reproduced | Share of cases whose test fails before the fix and passes with it |
| Wrong reproduction | Share where a test was offered that does not do that |
| Right commit | Share where the breaking commit was named |
| Wrong commit | Share where another commit was named. Saying "not sure" counts in neither |
| Builds recovered | Of the commits that do not install today, the share that install as of their date |
| Cost per issue | Mean cost of a case, from Langfuse; $0 for a free model |

Outages and rate limits are left out of every number. The weak model is compared with the strong one only on cases both finished, and the target is: reproduced and right commit within 10 points, wrong commit no higher.

With 30 to 50 cases, 10 points is only 3 to 5 cases, and with fewer it is less than that. The models may also have seen these public projects in training.

## Running it

```bash
GITHUB_TOKEN=... uv run python -m bench.collect find candidates.jsonl pallets/click pallets/flask
uv run python -m bench.collect build candidates.jsonl bench/kulpbench.jsonl
```

`find` only reads GitHub. `build` needs Docker and no token. Refused candidates go to `bench/kulpbench.rejected.jsonl` with the reason. An outage is not a refusal: nothing is written, and the next run tries that candidate again.

## Collecting the cases

317 candidates gave 24 cases, short of the 30 to 50 planned. None is checked by hand yet. The cases are in `bench/kulpbench.jsonl`, and every refusal and its reason is in `bench/kulpbench.rejected.jsonl`.

| Run | What changed | Cases |
|---|---|---|
| 1 | 114 candidates from 15 projects | 3 |
| 2 | The installer fixed, 88 refused candidates tried again | 0 |
| 3 | Suspects the search could not confirm kept for a person to judge | 11, then 1 removed (its suspect changed only documents) |
| 4 | 203 new candidates from 19 projects | 11 |

Half of the 24 were confirmed by undoing the suspect; the other half only the hand check holds.

Most common reasons for refusal, counted once for each test tried:

| Tests refused | Reason |
|---|---|
| 182 | The test passes on no earlier release tried |
| 142 | The test cannot be judged on the code before the fix |
| 107 | The test already passes before the fix |

A test that "cannot be judged" mostly uses a name or option the fix added, so it could never have run on the older code.

## Limits

- Whether a case is right depends partly on the code being measured, since the same search confirms it. This is why a person checks each one, and why some cases the search failed on are to be labelled by hand.
- Kulp keeps the packages for each commit's date as a Docker image and never removes them. Over a long run this fills the disk: about 100 GB in the fourth run. Removing them is safe, since they are built again when needed.
- A project whose tests need a package the sandbox does not install cannot give a case. It reads `pyproject.toml` and the usual `requirements` files, not `tox.ini`, `noxfile.py` or Poetry's own lists.
- Only the newest 300 merged fixes of each project are searched.
- The bug title and body are read as they are today. Edits made after the fix are only caught if they name a commit or pull request.
- The sandbox installer was improved after the first run showed it failing on some of these projects (`requests`, `attrs`, `arrow`). That was Kulp being changed by looking at benchmark projects, so results on them may flatter it a little. The same is true of the documents-only rule.

# Phase 2: Find the culprit

**Goal:** name the commit that broke it, or say "not sure".

**Built:** all seven tasks: the questions about git history, installing an old commit, the good/bad/skip answer for one commit, the search for a good release, the binary search, the confirm step, their place in `kulp run`, and a run on seven real regressions ([results](../../evals/phase2.md)): no wrong answer with a weak or a strong model.

## The idea

The test from Phase 1 is a yes/no detector: it fails today. If it passes on an old release, a commit in between changed that, and a binary search (`git bisect`) finds it. No model is called in this phase; test results make every decision.

## The whole step

[nodes/culprit.py](../../src/kulp/nodes/culprit.py) runs after `reproduce`, only if a test was accepted.

```mermaid
flowchart TD
    A[Accepted test] --> B{Fails on HEAD, installed as of its date?}
    B -->|no: flaky, passes, or will not install| N[next test]
    B -->|yes| C{Release where it passes?}
    C -->|no| N
    C -->|yes| D{Binary search finds one commit?}
    D -->|no| N
    D -->|yes| E{Confirmed from three sides?}
    E -->|no| N
    E -->|yes| F[culprit_found]
    N -->|no tests left| G["not_sure: a suspect if one was found,<br>else the first test's reason"]
```

Phase 1 keeps up to three accepted tests. Each gets its own attempt, with its own way of failing on HEAD to compare against, and the first confirmed commit wins.

While it works, `kulp run` prints a line for each stage and for each commit checked, to stderr. At the end it prints `Culprit: <commit> <title>` (exit code 0) or `Not sure: <reason>` (exit code 2), and the failing test either way. If Docker or git fails during the search, the answer is "not sure" with the error, so the reproduction is not lost.

## Git history

[services/gitrepo.py](../../src/kulp/services/gitrepo.py) asks `git` about the checkout that Phase 1 made.

| Function | Answers | Used for |
|---|---|---|
| `release_tags` | which releases existed at this commit, newest first | finding one where the test passes |
| `resolve_version` | which commit is "version 1.1" | trying what the reporter says worked, first |
| `merge_base` | where two branches split | a good release that is on another branch |
| `revert_on` | this code with one commit undone | confirming the suspect |
| `commit_date` | when a commit was made | installing packages as of that day |
| `subject`, `diff` | what the commit says and changes | showing the answer |

**Terms.** A *tag* is a name pinned to one commit, usually a release. A *revert* is a new commit that undoes an earlier one. A *merge commit* has two parents; undoing it means saying which side to keep, and Kulp keeps the first, the branch that was merged into.

Choices worth knowing:

- Only final releases count: `1.2`, `v1.2.3`, or with a name first, such as `pyparsing_3.0.9`. A release candidate or a tag like `latest` is left out.
- Releases are ordered by their numbers, so `1.10` is newer than `1.9`.
- Releases made after the commit under test are left out. Without that, a run on an old commit could pick a "good" release that already contains the fix.
- A version the reporter names is looked up among real tags. Anything else, including text that is not a version, gives no answer.
- `revert_on` works in a temporary second checkout (a git *worktree*), so the main one never changes. The result is kept on a branch named `kulp-revert`, so a later copy of the repository still has it.

**The repository is a stranger's, and this code runs on your machine, not in Docker.** Git can run scripts called *hooks* at points such as checkout and commit. Some machines are set up to take hooks from a folder inside the project, which would let the project run code on your computer. Every call here switches hooks off.

## Installing an old commit

A 2020 commit installed with today's libraries can fail for reasons that have nothing to do with the bug, and the search would blame the wrong commit. So `install` in [sandbox/docker.py](../../src/kulp/sandbox/docker.py) takes a date, and nothing newer than that date is used.

```mermaid
flowchart LR
    A[Choose a Python] --> B[List exact versions as of the date]
    B --> C{Same list built before?}
    C -->|no| D[Build the environment from the list]
    C -->|yes| E[Add the project on top]
    D --> E
```

1. **Python.** The newest one the project allows that was at least 180 days old on the commit's date (`pick_python`).
2. **List.** `uv pip compile --exclude-newer <date>` writes down every package and its exact version. It runs from inside the project, so that `-e .` in a requirements file means the project, and ignores the project's own `uv` settings. If that gives no usable list, it is tried once more without `dev` extras and requirements files.
3. **Environment.** Installing packages is the slow part, so the result is kept as an image named after the list (`env_key`). Commits that need the same packages share it.
4. **Project.** Added on top, without dependencies.

**Why the environment is built without the project.** Listing the packages runs the project's own setup code, so that code could write anything into the list. Kulp accepts only lines like `six==1.14.0`, and builds the shared environment from those lines alone. A project cannot leave files behind for a later commit to pick up.

**The date has a floor: April 2020.** Python 3.8 is the oldest Python here, and `uv` needs `setuptools` 40.8 (2019) to build a project that only has `setup.py`. So a commit from 2014 gets April 2020 packages, not 2014 ones. Its own code is still the 2014 code.

**What a real run showed.** click 7.1.2 (April 2020) installed on Python 3.8 with `setuptools` 46.1.3 and pytest 5.4.1, and its own 278 tests passed. more-itertools 8.12 (November 2021) installed on Python 3.9, and 530 passed. The build tools were old too, so no extra constraint was needed.

**Checking out old commits.** The search checks out from the folder Phase 1 made, not from GitHub (`checkout` clones a folder directly). That folder also holds the temporary revert commit, which GitHub has never seen.

## Good, bad or skip

`make_evaluator` in [analysis/bisect.py](../../src/kulp/analysis/bisect.py) builds the one question the whole search asks: `evaluate(commit)`. It checks the commit out, installs it as of its date, and runs the test up to `repeats` times (3).

| Runs | Answer |
|---|---|
| All pass | good |
| All fail with the same error type as on HEAD | bad |
| Anything else: mixed, another error, a timeout, or it would not install | skip |

It stops as soon as the answer must be "skip". **"Skip" is what keeps the search honest:** an old commit where the feature did not exist yet fails with a different error, and counting that as "bad" would blame the wrong commit.

**Limit.** Only the error *type* is compared, so two different `AssertionError`s look the same.

**What a real run showed.** For more-itertools issue 1192, `evaluate` answered "bad" for the buggy commit and for release 8.12.0 alike: that bug is as old as the feature. It took 105 and 44 seconds, so a search of a dozen checks takes many minutes.

**Disk.** A search checks dozens of commits, so each checkout and its image are removed once checked. What is left when the run ends, such as the checkout Phase 1 worked in, is removed when the sandbox session closes, also after a crash. The `kulp-env` images of installed packages are kept, because other commits reuse them.

## Finding a good release

The binary search needs two ends: a commit with the bug (HEAD) and an older one without it. `find_good` in [analysis/good_point.py](../../src/kulp/analysis/good_point.py) finds the older one.

1. If the reporter named a version that worked, try that first. It costs one check and often ends the search.
2. Otherwise go back through releases in growing steps: the 1st, 2nd, 4th, 8th, 16th newest and so on, and finally the oldest. Stop at the first that evaluates "good". "Bad" and "skip" both mean: keep going.
3. Give up after 10 of them. The answer is then "not sure", never "the oldest commit I tried".

A version the reporter names is ignored if it was released after HEAD, because it might pass only because it already contains the fix.

**Why growing steps.** The first version of this walked the newest releases one by one. more-itertools has 62 releases, and ten of them reach back only to 10.4.0, so anything older was lost. With growing steps, seven checks cover all 62. The price is that the release found may be further from the bug than needed, which costs the binary search two or three more checks.

## The binary search

`bisect` in [analysis/bisect.py](../../src/kulp/analysis/bisect.py) finds the first bad commit between the good release and HEAD. It lets `git bisect` choose which commit to check next, runs `evaluate` on it, and reports the verdict back, until one commit is left. Each check halves what remains.

**What a real run showed.** Searching more-itertools for the commit that introduced the `bucket` class: 2,268 commits, 11 checks, and the answer was the commit titled "Rename separate() to bucket()". This used a quick stand-in check, not Docker.

**A release on its own branch.** Projects often fix an old release on a side branch, so the good commit is not part of HEAD's history. The search then starts where the two split (the *merge base*), and only if the test passes there. Otherwise the answer is "not sure".

```mermaid
gitGraph
    commit
    commit id: "merge base"
    branch release
    commit id: "good release"
    checkout main
    commit
    commit id: "culprit"
    commit id: "HEAD"
```

**When it gives up**, always with a reason: the commits next to the change had to be skipped, the histories are unrelated, or 40 checks were not enough.

**The checkout never moves.** `git bisect --no-checkout` only records which commit is next; `evaluate` checks it out in a folder of its own. The bisect state is cleared even if a check crashes.

## Confirming the suspect

The binary search gives one commit. `confirm` in [analysis/confirm.py](../../src/kulp/analysis/confirm.py) checks it from three sides before Kulp will name it.

| Check | Must be | What it rules out |
|---|---|---|
| The suspect itself | bad | a fluke during the search |
| The commit just before it | good | the bug being older than the suspect |
| Today's code with the suspect undone | good | the suspect not being the cause |

The third is the strongest. Say a library released a breaking change around the same days: the commit before passes and the suspect fails, because each is installed as of its own date. Undoing the commit on today's code does not fix that, so the answer is "not sure".

The undone version is a new commit dated today, so it is installed with HEAD's date.

**When later changes are in the way.** A plain revert stops with a conflict if newer work touched the same lines, or merely the same changelog. Kulp then tries once more with `git revert -X ours`: where the two clash the later text stays, and the rest of the suspect is undone. The test decides whether what was undone was enough. If nothing can be undone, the answer is "not sure". If there is nothing left to undo because the commit was already reverted, it is not the cause.

**Why nothing cleverer.** Two ways of forcing a revert through were tried, and each named a wrong commit in a history built to catch it (see below). A revert that keeps later text is a *three-way merge*: it compares the common starting point with both sides, so a change can only land where that code now is, and it never overwrites newer work.

**A suspect that could not be confirmed.** When the first two checks hold and only the third does not, the answer is still "not sure", and the commit is printed as `Suspect, not confirmed`. It may well be right: too much was built on it to take it out. It may also be wrong, as in the library example above, so nothing later treats it as an answer.

**A commit that changes only documents** is never named, not even as a suspect. A README cannot break a test. When the test flips there, something outside the code changed, usually a dependency released between the two commit dates. The benchmark turned up a real one: a commit adding a comma to a README.

The same happens when all three checks hold but the test also fails on the release the reporter says works. The commit found is then older than that release, which contradicts the report, so either the test or the report is wrong.

**What a real run showed.** On a small package with a bug planted in its sixth of eight commits, with real Docker: HEAD was bad, release 1.1 good, the search found the commit in 2 checks, and all three confirmations held. Each check took 29–90 seconds. Confirm checks two commits the search had already checked, on purpose, as a second opinion.

## Trying it on real bugs

[evals/run_phase2.py](../../evals/run_phase2.py) runs `kulp run` on seven real issues whose breaking commit was found by hand, and marks each answer right, wrong or not sure. It writes each result down as it arrives, so a run that is cut off continues where it stopped.

The first run is what made the difference between "the parts work" and "the tool works": every unit test passed, and six of the first seven answers were "not sure". The three causes are in [the results](../../evals/phase2.md).

## Problems we hit

**Every check can be "skip" for a boring reason.** The first real run of the chain answered "skip" everywhere: the made-up package described itself in a way the `setuptools` of that month could not yet read, so it never installed. The answer "not sure" is right, but it should also say that installing failed. Task 6 has to carry that reason through.

**A plain revert rejected right answers.** On the first run over real bugs, the search found the correct commit for `pyparsing` issues 695 and 618, and Kulp still answered "not sure": the reverts conflicted, mostly in the changelog.

**Two fixes that named wrong commits.** The review of this phase broke both with a bug that is introduced, fixed and introduced again:

- `git revert -X theirs` (the older text wins) removed the later break along with the suspect, so the test passed and the first, long-fixed commit was named.
- Reverse-applying the commit's hunks with `git apply` was worse to spot: `git apply` searches for a place where a hunk fits, and put a removed line back into a different function, the one that was really broken.

Both are gone. `-X ours` rescues issue 695. Issues 618 and 504 are suspects: correct ones, but Kulp cannot show it.

**Nothing from before 2019 could be installed.** Real runs kept reporting "N of the commits tried could not be installed". The cause was the date cap itself: it hid every `setuptools` new enough for `uv` to build with. With the floor above, releases of `click` and `sqlparse` from 2009 to 2016 install. Code that only runs on Python 2 still cannot, and counts as "skip".

**Phase 1 ran a project's hooks.** While writing the git helpers we found that checking out a project could run the project's own scripts on your machine, outside Docker, on machines set up to take hooks from a project folder. A test reproduces it; `GIT_SETTINGS` now switches hooks off for every git command.

**A newer git changed one line of output.** The search knows it has finished when git prints `is the first bad commit`. Git 2.56 writes `first 'bad' commit`, with quotes, so on the CI runner no search ever finished: it re-checked until it gave up. Every test passed on this machine, which has git 2.47. Both wordings are now accepted, and a test tries each whatever git runs it.

**Old build tools cannot install in place.** The first real run failed on both projects with `no attribute 'build_editable'`. An "editable" install, which points at the source instead of copying it, needs `setuptools` from August 2022 or later. Kulp now tries it and falls back to a plain install.

## Test yourself

1. Why is a commit that fails with a *different* error "skip" and not "bad"?
2. Why is HEAD checked again, when Phase 1 already saw the test fail there?
3. The test passes just before the suspect and fails at it. Why also undo the suspect on today's code?
4. Why is the shared environment image built without the project in it?
5. The reporter's "version that worked" was released after the commit under test. Why ignore it?

<details><summary>Answers</summary>

1. An old commit may fail because the feature did not exist yet. Calling that "bad" would blame the wrong commit.
2. Phase 1 used today's packages. The search uses those of the commit's date, and three runs show whether the test is flaky.
3. The commits are installed as of different dates, so a library change could explain the difference. Undoing the commit cannot fix that.
4. Listing the packages runs the project's code, and the image is reused for other commits.
5. It may pass only because it already contains the fix.

</details>

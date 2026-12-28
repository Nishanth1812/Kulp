# Phase 3: Fix, approve, post

**Goal:** a maintainer sees the evidence and approves before anything reaches GitHub.

**Built:** task 1 of 7, explaining the culprit and writing a fix. It is not yet part of `kulp run`; task 3 connects it. It has passed its tests, which use a stand-in for Docker and the model, but **has not yet run on a real project**.

## Explain and fix

[nodes/fix.py](../../src/kulp/nodes/fix.py) takes a run that found a culprit and adds four things to it: `explanation`, `fix`, `test_after` (the new test with the fix in place) and `suite_note` (what the project's own tests said).

```mermaid
flowchart TD
    A[Culprit found] --> B[Explain: places from git, words from the model]
    B --> C{Do the project's tests run on HEAD?}
    C -->|no| X[no fix, and say why]
    C -->|yes| D[Model rewrites one changed function]
    D --> E{Passes the checks?}
    E -->|yes| F[fix: model]
    E -->|no, tries left| D
    E -->|no tries left| G[Undo the culprit]
    G --> H{Passes the checks?}
    H -->|yes| I[fix: revert]
    H -->|no| X
```

### What a fix must pass

Every candidate, whether a model wrote it or git undid the culprit, goes through the same three checks in a fresh Docker container:

1. The new test passes, every time it is run (three times).
2. The project's own tests have no failure they did not have before.
3. At least as many of them pass as before. A test that stops running is not listed as a failure, so counting failures alone would miss it.

Tests that already fail on HEAD are allowed; real projects often have some. If no test passes on HEAD at all, or they do not finish in 30 minutes, nothing can be checked, so no fix is offered.

Packages are installed as of HEAD's commit date, the same ones the culprit was confirmed with.

Two things can keep a suite run from reporting anything, and both are handled in a suite run only.

**pytest can hang writing up a failure.** To shorten a recursive traceback it compares local variables with `==`, and `pyparsing`'s `==` parses again. With the bad commit undone, one test that failed with a `RecursionError` took over 13 minutes to describe, so the candidate was never judged. A suite run only needs the names of the failed tests, so it asks for Python's own traceback (`--tb=native`), which compares nothing: 1.4 seconds instead of 58 for that test.

**A test can hang.** [sandbox/limit_plugin.py](../../src/kulp/sandbox/limit_plugin.py) fails any single test that passes 60 seconds, so the rest still run. It repeats the stop until the test lets go, because code can swallow one. It is not used on the new test: a bug can be a hang.

### The parts

[analysis/patch.py](../../src/kulp/analysis/patch.py) makes candidates and asks no model.

| Function | Does |
|---|---|
| `changed_definitions` | lists the functions and methods the culprit changed, with their line on HEAD |
| `replace_definition` | puts a model's function in place of one of them, or says why it cannot |
| `revert_fix` | takes the source changes of the undone culprit |
| `editable` | says whether a fix may change a file: Python only, never a test or anything under `.github/` |

Line numbers come from git and Python's parser. A model's explanation that cites a line is thrown away and replaced by "Commit … changed …", because a confident wrong line number sends a maintainer to the wrong place.

### Helping a weak model

The model is asked for one function at a time, which it can see whole, starting with the one the culprit added the most lines to: there are only so many attempts, and in `pyparsing` the function the real fix changes was ninth in file order, so it was never tried. A function too long to show in full is skipped: a model cannot write out what it was not given. Code repairs the usual slips:

- imports added above the function are dropped (if one was needed, the test fails)
- wrong indentation is redone
- decorators the model left off are kept, so a `@property` stays a property

A rejected reply is told why in the next question, and the same change is never run twice. A reply that does not come in time costs that attempt only; two in a row end the model attempts. If nothing passes, the undone culprit needs no model at all.

### A candidate is a commit

`commit_files` in [gitrepo.py](../../src/kulp/services/gitrepo.py) builds each candidate as a commit inside git's own store and never writes into the checkout. The repository is a stranger's: if one of its files were a symbolic link to somewhere on your machine, writing "to that file" would follow it. A commit cannot.

The sandbox then checks the commit out like any other.

### What passing does not prove

A fix that satisfies the tests can still be wrong: a model may write code that only handles the example in the new test. The project's tests catch some of that. The rest is why a person reads the diff before anything is posted.

## Test yourself

1. The new test passes and there are no new failures. Why can the fix still be rejected?
2. Why is a candidate a commit and not an edited file?
3. Why is the undone culprit tried after the model's rewrites and not before?
4. The culprit added a new module and broke a function. What does `revert_fix` change?
5. Why is the model's explanation dropped if it mentions a line number?

<details><summary>Answers</summary>

1. Fewer of the project's tests pass than before, so some stopped running.
2. Writing into a stranger's checkout can follow a symbolic link out of it.
3. A rewrite can fix the bug and keep what the commit added. Undoing throws the whole change away.
4. Only the source files the commit changed. The new module stays; the checks decide whether that is enough.
5. Models often get line numbers wrong. The ones shown come from git.

</details>

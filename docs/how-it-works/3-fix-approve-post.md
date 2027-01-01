# Phase 3: Fix, approve, post

**Goal:** a maintainer sees the evidence and approves before anything reaches GitHub.

**Built:** all of it: writing a fix, [somewhere to keep a run](#saving-a-run), [the pause for approval](#waiting-for-approval), [the review page](#the-review-page), [the connection to GitHub](#talking-to-github) and [posting](#posting). It has run from start to end [on real GitHub](#the-acceptance-run). Whether it finds fixes for harder bugs is not shown yet: [on two real ones](#on-real-bugs) it found none.

## Explain and fix

[nodes/fix.py](../../src/kulp/nodes/fix.py) takes a run that found a culprit and adds five things to it: `explanation`, `model_explained` (whether a model wrote it), `fix`, `test_after` (the new test with the fix in place) and `suite_note` (what the project's own tests said).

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

The model is asked for one function at a time, which it can see whole, starting with the one the culprit added the most lines to: there are only so many attempts, and in `pyparsing` the function the real fix changes was ninth in file order, so it was never tried. A function too long to show in full is skipped: a model cannot write out what it was not given. A reply that rewrites a different function the culprit changed is put in that function's place and run like any other; if two functions there have that name, it is refused. Code repairs the usual slips:

- imports added above the function are dropped (if one was needed, the test fails)
- wrong indentation is redone
- decorators the model left off are kept, so a `@property` stays a property

A rejected reply is told why in the next question, and the same change is never run twice. A reply that does not come in time costs that attempt only; two in a row end the model attempts. If nothing passes, the undone culprit needs no model at all.

### A candidate is a commit

`commit_files` in [gitrepo.py](../../src/kulp/services/gitrepo.py) builds each candidate as a commit inside git's own store and never writes into the checkout. The repository is a stranger's: if one of its files were a symbolic link to somewhere on your machine, writing "to that file" would follow it. A commit cannot.

The sandbox then checks the commit out like any other.

### What passing does not prove

A fix that satisfies the tests can still be wrong: a model may write code that only handles the example in the new test. The project's tests catch some of that. The rest is why a person reads the diff before anything is posted.

## Saving a run

A maintainer may approve hours after the run ends, perhaps after a restart, so the run is kept in Postgres. `kulp db-setup` creates the tables at `DATABASE_URL` and can be run again safely.

Two things are saved, for two readers:

| Saved | By | Holds | Read by |
|---|---|---|---|
| checkpoint | `open_checkpointer` in [graph.py](../../src/kulp/graph.py) | the whole run state, after every step | the agent, to carry on where it stopped |
| `kulp_runs` row | `Store` in [services/store.py](../../src/kulp/services/store.py) | what a person needs to decide, and the decision | the review page |

Both use the run's id (LangGraph calls it `thread_id`). The page never reads checkpoints, so it can run without LangGraph or any model library; a test holds `store.py` to that.

**The database is the guard, not the code.** Each change is one statement with its condition inside it: a decision is taken only `WHERE ... status = 'awaiting_approval'`, so two clicks cannot both win. Saving a run again does not overwrite the row, and a posted run can never be reopened.

Details that matter on a free host:

- A pooler usually sits in front of the database, so no prepared statements are used.
- A run is long enough for an idle connection to be dropped, so the checkpointer tests each connection before using it.
- Postgres refuses a NUL character or half a surrogate pair, and test output can hold both, so they are cleaned on the way in.
- A saved run is read back only into Kulp's own types. Anything else in the database stays plain data.

The unit tests use a stand-in connection. The SQL itself was run against Postgres 17 in the [acceptance run](#the-acceptance-run).

## Waiting for approval

With `DATABASE_URL` set, `kulp run` ends by saving the run and waiting. Without it there is nobody to ask, so the run just prints its answer.

```mermaid
flowchart TD
    A[reproduce] -->|reproduced| B[find culprit]
    A -->|not reproduced| Z[end]
    B -->|culprit found| C[explain_fix]
    B -->|not sure| D[publish_review]
    C --> D
    D --> E[approve: stops here]
    E -->|approved| F[post]
    E -->|rejected| Z
    F --> Z
```

- `publish_review` writes the row: the test, the runs, the culprit, the explanation, the fix and a draft comment. It never overwrites a row.
- `approve` calls LangGraph's `interrupt()`, which saves the state and stops the program. Nothing is left running.
- `kulp resume <run-id>` loads the state and carries on. It needs the database, a GitHub token and Docker (to run GitHub's server), but no model and no checkout, so it can run on another machine.

**The decision comes from the database, never from whoever calls `resume`.** Calling it for a run nobody approved is an error, so starting it cannot post anything.

**`interrupt()` runs its step again from the top on resume.** That is why writing the row is a separate step before it: nothing in `approve` may write anything.

**Stopping part way is safe.** If posting fails, the next `resume` runs only the posting, with the decision the database holds then. A run that has finished stays finished. Two `resume` calls at the very same moment are kept apart by [the posting step](#posting).

[Posting](#posting) is the only step after approval.

## The review page

```
uv run --env-file .env kulp serve
```

[web/app.py](../../src/kulp/web/app.py) is a small Flask page at `http://127.0.0.1:5000`. `kulp run` prints the address of each run's page. It opens with the answer (which commit broke it, or why that is not known) and the trail of commits Kulp tested, oldest to newest, with a key. Then it goes through what happened in numbered steps: the test written from the issue, what it did on the latest code, the table of commits it was run on with each result, and the fix with what the tests did with it. A short list of results sits alongside, and the draft comment to edit comes last. Everything in the [evidence](#the-evidence) is on the page, because you should see what will become public before you approve it.

The dots on the trail appear in the order they were tested. The space between two of them grows with the number of commits skipped, but slowly (by its logarithm), so a search over thousands still fits.

| Button | Does |
|---|---|
| Preview | shows the comment as GitHub will; nothing is saved |
| Save edits | keeps the comment; the run stays waiting |
| Approve | records the decision, then carries the run on in the background |
| Reject | records the decision; nothing is posted |

**Preview asks GitHub.** The text goes to GitHub's own [Markdown service](https://docs.github.com/en/rest/markdown/markdown), so what you see is what will be posted, and Kulp needs no Markdown library. Nothing is posted, but the draft does leave your machine. If GitHub cannot be reached, the page says so and keeps your text. The page has no script, so Preview is a form button that brings the page back, and Write is a radio button that only CSS reacts to.

The page imports Flask, the run table and two small GitHub calls, so it can be deployed without LangGraph or any model library; a test holds it to that. Carrying a run on needs those, which is why `create_app` is handed a `resume` function: `kulp serve` passes one that calls the graph.

**This page is what stands between the model's words and your GitHub account**, so:

- A password of 20 characters or more signs you in. The key that signs the cookie must be 32 at least, because whoever guesses it needs no password.
- Every decision carries a token from your session, so another site cannot post the form for you. The cookie is `HttpOnly` and `SameSite=Lax`, and `Secure` everywhere except `kulp serve`, which listens on your machine only.
- The issue, the test and the model's text are all untrusted. They are escaped, and the page allows no script at all. The preview is the one piece of HTML shown as it is: GitHub has cleaned it, and the ban on scripts still holds.
- No other site may frame the page, so nobody can trick a click onto Approve.
- Enter in the form presses **Preview**, a harmless button.

One address gets [10 tries in 15 minutes](4-deploy.md#guessing-the-password).

**If carrying on fails** (GitHub down, say), the run goes back to waiting and the page shows why, so Approve can be clicked again. A rejection is never undone. If `kulp serve` is stopped in the middle, run `kulp resume <run-id>`.

**The look means something.** The page is black on white. Green and red are the only colours, and they mean what they mean in git and in a test run: added and passes, removed and fails. On the trail a ring passes and a disc fails, so it also reads without colour, and the culprit is the first red. Keep new parts to that. Code is shown without ligatures, because a font that draws `!=` as one sign hides what is really in a diff. The logo is a "k" drawn as a commit graph, with the culprit where its lines meet: [the icon](../../src/kulp/web/static/icon.svg), [the banner](../images/banner.svg).

## Talking to GitHub

Reading an issue uses GitHub's REST API ([Phase 1](1-reproduce.md)). Writing goes through [GitHub's own MCP server](https://github.com/github/github-mcp-server), run from a pinned image, and [services/github_mcp.py](../../src/kulp/services/github_mcp.py) is the client.

The server offers dozens of tools. `GITHUB_TOOLS` limits it to the five Kulp calls, so it cannot merge, delete or change settings even if something asked it to:

| Method | Tool |
|---|---|
| `comments` | `issue_read` |
| `comment` | `add_issue_comment` |
| `create_branch` | `create_branch` |
| `push_files` | `push_files` |
| `open_pr` | `create_pull_request`, ready for review |

- **The token** is passed in the server's environment, never in its arguments, which other programs can read. Use a fine-grained token for the one repository, with Contents, Issues and Pull requests set to read and write. A classic token needs the whole `repo` scope, which reaches every repository you have; with less, the server hides the tools that write.
- **Comments are read a page at a time** until a short page: GitHub gives 30 unless asked, and 100 at most. A missed comment would mean posting twice.
- **A branch that is already there is not an error**, because an earlier, half-finished attempt made it.
- **The tests use a fake server** with the real one's reply shapes. The real image's argument names are saved in [a fixture](../../tests/fixtures/github_mcp_tools.json), and a test fails if Kulp sends one that is not there. To move to a newer image, list its tools again and update both.

- **Replies come in two shapes.** A client with a current protocol gets `{"comments": [...]}` and `html_url`; an older one gets a bare list and `url`. The fake server first copied the wrong one, so every test passed and every real post failed.

## Posting

[nodes/post.py](../../src/kulp/nodes/post.py) is the only code that writes to GitHub, and it does nothing without an approval. It posts the comment **as approved**. If a pull request was asked for, it goes on a branch `kulp/issue-<number>-<run id>` holding the fix and the new test.

**Exactly once.** Posting can fail half way and be tried again, or two `resume` calls can overlap. Three things stop a double post:

1. The comment ends with `<!-- kulp-run:<id>:<key> -->`, invisible on GitHub. The key is random and made when the run is saved, so a stranger cannot plant the marker first. If a comment with it is there and holds the approved text, nothing more is posted; if it holds something else, posting stops with an error.
2. Checking and posting happen under a database lock for that run, so two callers take turns. The lock lasts as long as one transaction, which works behind a connection pooler, and goes if the process dies.
3. A branch or pull request left by an earlier try is accepted as it is, and still gets its evidence.

### The evidence

A pull request Kulp opens gets a document attached, "Kulp evidence", so nobody has to take its word:

- what the new test did before and with the fix, and what the project's own tests did;
- every commit that was tested to find the culprit, oldest first, with its title and the result;
- the test's output, before and with the fix;
- which parts a model wrote, and which model;
- the run's id and the exact commit that was tested.

`render_evidence` builds it from the saved run, not from the comment, so editing the comment cannot change it.

It uses GitHub's [pull request artifacts](https://docs.github.com/en/rest/pulls/artifacts). The MCP server has no tool for them, so this is the one write that goes over REST. Publishing under the same name replaces the document, so a retry never adds a second. **The feature is in public preview**: if GitHub refuses, the same text is posted as a comment on the pull request instead.

**The repository may have moved on.** The fix is whole files, so pushing them over newer ones would undo other people's work. Before opening a pull request, `post` asks GitHub which files changed since the commit Kulp worked on. If one of them is a file it would push, or GitHub cannot say (history rewritten, more than 300 files), there is no pull request and the diff goes in the comment instead.

**Text that cannot bite.** The draft is built from the issue, the commit and the model, all untrusted. `safe_markdown` wraps `@names` in backticks so nobody is notified, turns stray backticks into quotes and escapes HTML, so none of it can swallow the rest of the comment. Code goes in a fence longer than any run of backticks inside it. What you then type on the review page is posted as you typed it, mentions included.

## On real bugs

Two bugs with a known culprit (`click` issue 1980 and `pyparsing` issue 695), each with the weak free model (`liquid/lfm-3-1.7b`) and the strong one (`nvidia/nemotron-3.5-super-vl`).

| Bug | Model | Fix | Explanation | Time |
|---|---|---|---|---|
| `click` 1980 | weak | none passed | plausible | 16 min |
| `click` 1980 | strong | none passed | read backwards: described the culprit as if it were the fix | 68 min |
| `pyparsing` 695 | weak | none passed | wrong: blamed a repeat counter | 25 min |
| `pyparsing` 695 | strong | none passed | right | 70 min |

- **Every rejection had a real reason.** No broken fix got through, which is the part code is responsible for.
- **No fix was found, so this shows nothing yet about weak against strong.**
- **Both bugs are hard here.** The real `pyparsing` fix is about 50 lines that add a method and rewrite another, more than one rewritten function. Undoing the culprit is not possible for either: later code depends on it.
- **The explanation is the model's opinion.** Only its file and line numbers come from code. A maintainer should read it as a lead, not a finding.
- **The `click` runs came before two changes:** trying the function with the most added lines first, and telling the explanation question which way round the commit goes. They have not been repeated.

## The acceptance run

The whole path, on a small test repository with a bug planted in an old commit, with the weak free model (`liquid/lfm-3-1.7b`), Postgres 17 and the real GitHub:

- It named the right commit, explained it correctly and found a fix on the first attempt, in about four minutes. The fix works but is untidy: it imports `re` and defines a table again inside the function.
- GitHub showed nothing until Approve was clicked. Then there was exactly one comment and one pull request (a draft then; Kulp now opens it ready for review).
- A second Approve for the same run was refused, and GitHub still had one of each.
- A second run, after the evidence was added, attached it to its pull request at the first try.

**What it does not show:** the bug was small and planted, so this proves the path and not how often a fix is found. The new test also only checks that the call no longer crashes, because the bug was a crash. A fix that returned a wrong number would pass it, and only the project's own tests could catch that.

## Problems we hit

These came out of the real runs. The first three would have broken any use of Kulp on Linux.

- **Nothing installed on Linux**, and containers outlived a Kulp that was killed. See [Phase 1](1-reproduce.md#problems-we-hit).
- **The suite never finished** with the culprit undone: pytest hung writing up a `RecursionError`. I first took it for a hanging test and built the per-test limit; the limit is still useful, but it was not the cause.
- **One model question lasted over 20 minutes**, because the provider kept the connection open. Every reply now has a time limit.
- **The weak model sent back nothing**, having spent its reply limit thinking. A cut-off reply is asked for again with less reasoning.
- **The function the real fix touches was never tried**, being ninth in file order with eight attempts.
- **Good replies were thrown away.** Asked to rewrite `_InfixNotation.__init__`, the strong model rewrote `nested_expr`, the function it blamed. That reply is now tried where it belongs. The runs above came before this change.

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

6. Why does the guard sit in the `UPDATE` statement and not in an `if` before it?
7. Why is there a `kulp_runs` table when the checkpoint already holds everything?
8. Why does `approve` not write the review itself before calling `interrupt()`?
9. Why does `create_app` take a `resume` function instead of calling the graph?
10. Why is Preview the first button?
11. Why is the server limited to five tools when the token already limits what can be done?
12. Checking for the marker comment before posting is not enough on its own. Why?
13. Why is a pull request skipped when an unrelated-looking commit touched `pkg/a.py`?
14. Why is the evidence built from the saved run and not from the approved comment?

<details><summary>Answers</summary>

6. Between the `if` and the write, a second click could pass the same `if`.
7. The review page must be small: reading checkpoints would pull in LangGraph and depend on its storage format.
8. Resuming runs the step that was interrupted again, so the write would happen twice.
9. Calling the graph would make the page import LangGraph and everything behind it.
10. Enter presses the first button, and an accidental Enter must not approve.
11. The token's permissions still allow closing issues or overwriting files. The tool list removes the ways to ask.
12. Two callers can both look, both see no comment, and both post. The lock makes the second look after the first has posted.
13. Kulp pushes the whole file as it was, plus its fix. That would silently remove the newer change.
14. The comment can be edited before it is approved. The evidence has to say what was really run.

</details>

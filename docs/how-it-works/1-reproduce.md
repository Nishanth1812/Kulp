# Phase 1: Reproduce the bug

**Goal:** turn one GitHub issue into a test that fails for the reported reason, or say it cannot.

**Built so far:** the foundations and the issue reader and the Docker sandbox with its MCP server, the model interface, fact extraction, context building, test checks, the two steps that use them, and the command that runs it all (Tasks 1–10 of 11).

## The pieces of Phase 1

| Task | Piece | Built |
|---|---|---|
| 1 | Project setup, settings, data models | yes |
| 2 | Reading an issue from GitHub | yes |
| 3 | Docker sandbox | yes |
| 4 | The sandbox as an MCP server | yes |
| 5 | Talking to the model | yes |
| 6 | Extracting facts from the issue | yes |
| 7 | Building context | yes |
| 8 | Checking tests | yes |
| 9 | The two steps: intake and reproduce | yes |
| 10 | Graph and command line | yes |
| 11 | First run with real models ([results](../../evals/phase1.md)) | run, without traces |

## Project setup

[pyproject.toml](../../pyproject.toml) describes the project to `uv`, the tool that manages Python and libraries.

- `dependencies` is what the web page needs. The `agent` group adds everything else.
- `[project.scripts]` creates the `kulp` command. It points at `main` in [cli.py](../../src/kulp/cli.py).
- `uv.lock` records exact versions, so another machine installs the same ones.
- The code sits in `src/kulp/`. Python cannot import it just because you are in the project folder; `uv sync` installs it into `.venv`.

## Settings

[config.py](../../src/kulp/config.py) reads environment variables into one `Settings` object.

`from_env` does three things in order: it checks the provider is one of the three, looks up that provider's key variable in the `PROVIDERS` table, and fills optional values. A blank value counts as not set, because `.env` files are full of blank lines. Numbers arrive as text, and Pydantic converts them or rejects them. `KULP_CONTEXT_CHARS` must be at least 1000; less cannot hold a question.

It takes the environment as an argument. Real code passes nothing and gets `os.environ`; tests pass a dictionary, so they never depend on your machine.

## Data models

[models.py](../../src/kulp/models.py) holds the shapes of the data, as Pydantic classes. Pydantic checks types when an object is created, so `status="done"` fails immediately.

| Model | Represents |
|---|---|
| `BugReport` | The issue, turned into fields |
| `Workspace`, `InstallResult`, `RunResult` | What the sandbox did |
| `ReproTest` | A test file: path and code |
| `RunState` | The whole run |

`RunState` can be turned into JSON and back without loss. Phase 3 depends on that to pause a run and resume it on another machine.

## Reading an issue

[services/github.py](../../src/kulp/services/github.py) has two public functions.

`parse_issue_url` accepts only `https://github.com/<owner>/<repo>/issues/<number>` (a trailing slash or `#issuecomment-…` is fine). It is strict because the owner and repository go into an API address, and later into a `git clone`.

`fetch_issue` asks GitHub for the issue and then its comments, and returns `title`, `body` and `comments` as plain text. Details that matter:

- **Pull requests are refused.** GitHub also serves them from the issues address, and a pull request's description often explains the fix.
- **`as_of` hides the future.** Phase 5 tests Kulp on bugs that are already fixed, where a later comment may name the answer. Comments written *or edited* from that moment on are dropped.
- **The token goes to GitHub's API only.** A renamed repository redirects within that API and keeps the token; a redirect to anywhere else loses it. Without a token GitHub allows about 60 requests an hour.
- **Failures are one kind of error.** A wrong number, no network or a timeout all raise `RuntimeError` naming the request.
- **Tests do not touch the network.** `fetch_issue` takes the function that does the request (`get`), so a test passes a dictionary lookup instead.

Two limits: comments are read up to 5,000, and `as_of` does not rewind the title or body, which GitHub gives as they are today.

```
$ uv run python -c "from kulp.services.github import *; print(fetch_issue(*parse_issue_url('https://github.com/pallets/click/issues/3937')).keys())"
dict_keys(['title', 'body', 'comments'])
```

## Checking it against real issues

The unit tests use made-up answers, so they only prove the code does what we thought GitHub does. [scripts/check_issues.py](../../scripts/check_issues.py) checks that belief on the 121 addresses in [issues.txt](../../scripts/issues.txt): busy, old and new issues from 20 Python projects, text that is not English, renamed repositories, pull requests and numbers that do not exist.

Each issue is read twice, by `fetch_issue` and through GitHub's other API (GraphQL), and title, body, comments and the `as_of` cut must agree. Two separate routes agreeing is stronger evidence than the code agreeing with its own test.

```
GITHUB_TOKEN=$(gh auth token) uv run python scripts/check_issues.py
```

Result on 2026-12-22: 115 issues, 3 pull requests and 3 missing numbers, 2,408 comments compared, no differences. 12 of the issues have more than 100 comments, and Kulp then saw only the first 100 of those; it now reads them all.

## The sandbox

[sandbox/docker.py](../../src/kulp/sandbox/docker.py) runs a stranger's repository, and a test a model wrote, without letting either touch your machine. It has three steps.

1. **`checkout`** keeps one local mirror of each repository and makes a fresh folder for one commit. Files keep their Unix line endings, even on Windows, and nothing in the folder names a path on your machine.
2. **`install`** starts a container, copies the folder in, installs the project and its test libraries, and saves the result as an image named `kulp-ws:<id>`. This is the slow step, done once.
3. **`run_test`** starts a new container from that image, writes the test file from standard input, runs pytest and reads its report. The container is deleted afterwards.

`parse_junit` turns pytest's report into `passed`, `failed`, `error` or `timeout`, plus the exception type. `error` means no test really ran (a syntax error, a missing module, everything skipped), so it never counts as reproducing a bug.

| Protection | How |
|---|---|
| Your keys and files | No environment variables and no folders are passed to a container |
| Network during tests | `--network none` |
| Runaway code | Limits on memory, CPU and processes, and a time limit that kills the container |
| Extra rights | All Linux capabilities dropped, no gaining new ones |
| Printed text posing as the report | The report follows a marker that is random for every run |

Two limits. **Installing has network access**, because libraries must be downloaded, and the project's own install code runs then. It gets no keys, but it can reach services on your network and your machine. **A result is only as honest as the code that produced it.** The project's own code runs in the same process as pytest, so a hostile project can fake a pass or a failure. Nothing inside the container can prevent that, which is one reason a person reads the test and the evidence before anything is posted.

Each `kulp-ws` image is deleted with its checkout. Two things are kept to save time, and grow without limit: the `kulp-env` images of installed packages and the repository mirrors in `KULP_WORKDIR` (`~/.cache/kulp` unless set). Delete them when disk runs short: `docker images kulp-env` lists the images.

git runs on your machine, not in Docker: cloning, checking out, reading history and building the fix's diff, all with hooks and LFS filters switched off. Only installing and testing run in the container.

Tried on `pallets/click`: install took 20 seconds (with the base image already downloaded, 1.5 GB), a test that opens a connection failed with `Network is unreachable`, an endless loop was stopped at its time limit, and click's own suite gave 2,658 passes and 24 failures. The image lacks the `less` program, which the failing pager tests shown in the log appear to need.

## The sandbox as an MCP server

MCP (Model Context Protocol) is a standard way for one program to offer "tools" to another. The sandbox offers four: `checkout_commit`, `install_project`, `run_test` and `remove_workspace`.

- [sandbox/server.py](../../src/kulp/sandbox/server.py) is only a wrapper: each tool calls the matching function in `docker.py`.
- [sandbox/client.py](../../src/kulp/sandbox/client.py) is what the rest of Kulp uses. `Sandbox` starts one session, keeps it open for the whole run, and offers ordinary methods, so no other code has to deal with async.

```python
with Sandbox(server_process(settings.workdir)) as sandbox:
    workspace = sandbox.checkout("https://github.com/pallets/click", "HEAD")
    sandbox.install(workspace.id)
    result = sandbox.run_test(workspace.id, "tests/test_basic.py")
```

The server runs as a separate process and talks to the client over its standard input and output. The MCP library passes it only basic variables such as `PATH`, so your model key and GitHub token never reach the part that handles untrusted code. In tests the client connects to the server object directly, with no second process.

Why MCP and not plain function calls: the build plan asks for it, and it keeps the sandbox usable by any other MCP client.

## Talking to the model

[services/llm.py](../../src/kulp/services/llm.py) is the only place that calls a model. Everything else calls `ask`:

```python
answer = ask(llm, system, question, "judge", parse_yes_no)   # True, False or None
```

A weak model cannot be trusted to return JSON, so the program asks for one of three simple shapes and reads it in code:

| Parser | Accepts | Gives `None` when |
|---|---|---|
| `parse_code` | the last Python code block | there is no complete block |
| `parse_yes_no` | a reply that starts with a plain yes or no | the answer is hedged, such as "not sure" or "yes and no" |
| `parse_fields` | `NAME: value` lines | any name is missing or empty |

If the reply cannot be read, `ask` asks once more and names the format. After that it returns `None`, and the caller must treat that as "no answer", never as a guess. All three parsers throw away a reasoning model's `<think>` text first.

There are two clients behind the same `complete` method, picked by `make_llm`. Groq and OpenRouter use the `openai` library; Gemini uses Google's. Both wait and retry on rate limits. If the provider still gives nothing, they raise `LLMError`, which means "the service failed", not "the model answered badly". One reply, retries included, may take `KULP_MODEL_TIMEOUT_S` seconds (600); after that the call raises `LLMTimeout`, a kind of `LLMError`. A reply that cannot be read is asked for once more, with its own limit, so one question can take twice as long. The libraries' own timeouts are not enough: a provider can keep a busy request alive for ever by sending blank lines.

**Tracing.** With `LANGFUSE_*` keys set, every call is recorded in Langfuse, including the prompt. Prompts contain the issue and code from the target project. Without keys, nothing is sent and nothing is printed.

## Facts from the issue, without a model

[analysis/extract.py](../../src/kulp/analysis/extract.py) reads what code can read reliably, so a weak model is not asked to.

| Function | Finds | Example |
|---|---|---|
| `traceback_error` | the exception type and message at the end of the last traceback | `ValueError`, `bad date` |
| `worked_version` | a version the reporter says was fine | "worked in 1.2.3" gives `1.2.3` |
| `code_blocks` | fenced blocks that really are Python, `>>>` sessions included | the reporter's example |
| `wrap_snippet` | turns that example into a test | see below |

`wrap_snippet` puts the whole example inside `def test_kulp_issue():`. A failing import then fails the test, which is what the reporter saw, instead of stopping the file from loading. It rewrites the code from its syntax tree, not by indenting the text, so multi-line strings are unchanged, and it unwraps `if __name__ == "__main__":`, which would otherwise never run. A pasted `test_` function that takes no arguments is also called, or it would be defined and never run.

When unsure these return nothing. A missed fact costs a model call later; a wrong one sends the run after the wrong bug.

Run over the 121 real issues (115 are issues): an error type in 16, runnable code in 32, and a version in only 1. That one was a version of a library the project depends on (`urllib3`), not of the project, so later steps must treat it as a hint and check it.

## Choosing what to show the model

A project can be millions of characters; a small model reads a few thousand well. [analysis/context.py](../../src/kulp/analysis/context.py) picks the pieces, in this order, until the limit is reached:

1. **Working import lines** for the names the issue mentions, so the model does not guess module paths.
2. **Code the traceback points at**, deepest frame first.
3. **Code the issue names**: in backticks, followed by `(`, in `snake_case` or `CamelCase`, or quoted in a Python error message.
4. **One short existing test**, as an example of the project's style.

A long class is shown as its method signatures, a long function is cut, and no single piece may take more than a third of the space. `@overload` stubs are skipped, because the real body is elsewhere. It returns nothing when the issue names nothing it can find, which is normal for feature requests.

**Speed.** Parsing every file of `sympy` took over a minute. Reading text is cheap, so a file is parsed only if it defines a wanted name. That is 4 to 8 seconds on `sympy` and under a second on `click`.

**Safety.** The repository is a stranger's and is read on your machine, so a link that points outside the checkout is never followed. Otherwise a repository could have your files sent to the model.

## Deciding whether a test reproduces the bug

A failing test proves nothing by itself: it may fail because the test is wrong. [analysis/gates.py](../../src/kulp/analysis/gates.py) filters in three stages, cheapest first.

1. **`static_check`, before running.** The test must parse, have a `test_` function, use the project in every test function, and not fail on purpose. Without the last rule a model could write `raise ValueError("invalid date")` and look exactly right.
2. **`mechanical_verdict`, after running.** Code decides the clear cases.

| What happened | Verdict |
|---|---|
| The test passed, errored or timed out | reject |
| `ImportError`, `NameError` and similar, when the issue reports something else | reject (the test is broken) |
| A different exception from the reported one (a reported `ImportError` also matches `ModuleNotFoundError` with the same message) | reject |
| The reported exception with the reported message | accept |
| Anything else, including a bare `AssertionError` | unsure |

3. **`judge_failure`, only when unsure.** The model is asked three times whether the failure is the reported problem, and all three answers must be yes. The questions are asked at a temperature above zero, otherwise it would be one answer repeated. In the real runs this vote said yes to nearly everything, so a result that rests on it says "read the test".

Messages are compared without file paths and object addresses, which differ between machines, and a match shorter than 10 characters does not count.

Checked against real code: of 697 tests in `click` and `requests`, `static_check` rejected 4, none of which runs the project inside the test (two run it in a separate Python process, which this check cannot see). For 11 kinds of error, the text a user would paste and what pytest reports matched in 9 and went to the model in 2.

## The two steps

A step is a function: it reads the run state and returns the fields it filled in. Everything it needs from outside (model, sandbox, settings, issue reader) comes in one object, `Deps` ([deps.py](../../src/kulp/deps.py)), so tests pass fakes.

**Intake** ([intake.py](../../src/kulp/nodes/intake.py))

1. Read the issue from GitHub.
2. Code pulls out the error type, error message and the version that worked. The reporter's own text is read before the comments.
3. The model writes three short lines: summary, expected, actual. It is asked for the version only if code found none, and that answer is kept only if the issue really contains it.
4. Check out the project.

If the model's reply is unreadable, the title is used as the summary and the run carries on.

**Reproduce** ([reproduce.py](../../src/kulp/nodes/reproduce.py))

```
install the project ──fails──> "failed"
        │
run the reporter's own snippets as tests
        │
one failed with the reported message? ──yes──> done, no test asked from the model
        │ no
ask the model for a test (up to 8 times), check each, keep up to 3
        │
    none kept? "not_reproduced"     otherwise "reproduced"
```

- Every candidate, the reporter's or the model's, goes through the same checks: code check, run in the sandbox, verdict.
- A rejected test's reason goes into the next question, so the model does not repeat the mistake.
- The first question is asked at temperature 0 (the most likely answer), later ones at 0.7 (different answers).
- A test already tried is not run again.
- If the reporter named a version that worked, an accepted test is also run on that release (built as of its date). Failing there in the same way means the test is probably wrong, so it is set aside and the model is told why. A skip, such as a feature that did not exist yet, says nothing. If every accepted test fails there, they are used all the same, because the reporter may be wrong; what the search then finds is only a suspect.
- The model gets a skeleton with the imports already written, then the relevant code, all within `KULP_CONTEXT_CHARS`.
- If the model service fails after a test was accepted, the accepted test is kept.

**What a real run showed.** On more-itertools issue 1411 the reporter's snippet became the test and no model wrote anything. The issue makes two complaints: wrong lengths are silently accepted, and an empty input crashes with `IndexError`. The test only proves the crash, so a fix for the crash alone would turn it green. A test that runs is not the same as a test that covers the whole report.

## The graph and the command

**Graph** ([graph.py](../../src/kulp/graph.py)). LangGraph is given the two steps and the order: `intake`, then `reproduce`. Each step returns only the fields it filled in, and LangGraph merges them into the run state. Two plain function calls would do this today. The graph is there because a later phase has to stop, save the run, wait for a person's approval and carry on, which LangGraph does for us (that is what `checkpointer` is for).

`run` gives the run an id, records it in Langfuse under that id, and always sends the trace, even when a step raises. The traced function takes no arguments, because Langfuse records arguments and `deps` holds the API keys.

**Command** ([cli.py](../../src/kulp/cli.py)). `kulp run <issue-url> [--ref SHA]`:

1. Check the address, then read the settings, so a typing mistake fails at once.
2. Start the sandbox server and the model client, and run the graph.
3. Print the result and set the exit code: 0 a culprit was found, 2 no culprit was named (or the bug was not reproduced), 1 error.

Three details:

- A wrong option also exits 1. `argparse` would exit 2, which here means "no culprit".
- Output is forced to UTF-8. A redirected Windows console cannot print some characters and would crash at the very end of a run.
- Control characters are removed before printing, so text from an issue or a model cannot drive your terminal.

`--ref` exists because `HEAD` often already has the fix. To reproduce a closed issue, pass a commit from before it was fixed.

## Worked example

```
$ KULP_PROVIDER=groq KULP_MODEL=some-model GROQ_API_KEY=abc uv run python -c "from kulp.config import Settings; print(Settings.from_env())"
provider='groq' model='some-model' workdir=WindowsPath('C:/Users/<you>/.cache/kulp') repeats=3 context_chars=12000 attempts=8
```

The key is not printed. Leave out the model and you get `ValueError: KULP_MODEL is not set`.

## Run it yourself

```
uv venv
uv sync --extra agent      # installs the libraries and the kulp package
uv run pytest -q
```

On Windows the tests of the scripts that run inside the container are skipped. Continuous integration runs them on Linux.

Copy `.env.example` to `.env` and fill it in when a task needs a model (Task 5 onwards). `.env` is ignored by git. Kulp does not read the file by itself; `uv` does when asked:

```
uv run --env-file .env python -c "from kulp.config import Settings; from kulp.services.llm import make_llm; print(make_llm(Settings.from_env()).complete('Answer briefly.', 'Say YES.', 'hello'))"
```

## Problems we hit

**Found by the final review.** A traceback pasted inside a list, or cut off before its last line, could make `Expected:` look like the exception type, and then every correct test was rejected. `pytest.raises` seeing nothing was read as an exception called `Failed`. A pasted pytest test was defined but never called. Commands inside the sandbox server could read the pipe it talks to the client through.

**Blank tracing keys still sent traces.** `.env.example` leaves the Langfuse keys empty, and Langfuse counts an empty key as set. It sent every prompt and got back `401 Unauthorized`. Tracing is now switched off unless both keys have a value.

**The model never saw the reporter's code.** Once intake had written its one-line summaries, the issue body was left out of later questions. A weak model then guessed how to call the code and wrote a test that failed for its own reasons. The body is now included. See [the results](../../evals/phase1.md).

**A failed vote threw away a good test.** If the provider failed while judging a later test, the run stopped and lost the tests already accepted.

**The model judge says yes to almost anything.** In the real runs it approved 118 of 119 votes, including wrong tests. Do not count on it; running the test is what filters.

**A repeated test lost its rejection reason.** When the model sent the same test twice, the only feedback became "already tried", so the next question had nothing to learn from, and the final message did not say why it failed. The reason is now kept with each test.

**Renamed repositories lost the token.** GitHub redirects an old address such as `tiangolo/fastapi`, and the second request went out without the token, to stop it leaking to another site. Anonymous requests get only 60 an hour, and a renamed private repository would look missing. The fix keeps the token only when the redirect stays on `https://api.github.com/`.

**Some projects list test libraries in a new place.** `click` puts them under `[dependency-groups]`, which installing the project does not include. `install` now asks for the groups named `test`, `tests`, `testing` and `dev`.

**Others list them in `requirements` files.** `install` also reads `requirements.txt`, files at the top named like `requirements*test*.txt` or `requirements-dev.txt`, and the test list inside a `requirements/` folder. A file there called `tests.in` is used instead of the pinned `tests.txt` made from it.

**One `dev` tool could sink the whole install.** `attrs` asks for a documentation tool that no longer resolves. If everything together cannot be installed, Kulp asks again for only the project and its test extras and groups.

**The MCP library hides error messages.** A tool that raised an error reached the client as just "Error executing tool run_test". The server now passes the reason on.

**Slow start-up can look like a hang.** On the development machine, starting Python with these libraries has taken anything from a few seconds to over a minute, and the separate-process test from 4 to 40 seconds. Short time limits reported it as stuck; with longer ones it always finished.

**Nothing could be installed on Linux.** `docker cp` keeps the owner a file has on the host, but on Docker Desktop for Windows everything arrives owned by root. Root in the container has no capabilities, so on Linux it could not write into a project owned by another user: builds failed and no new test could be saved. The sandbox now sends its own archive with every file owned by root, rather than giving the container more rights.

**A reasoning model answered nothing.** The weak free model thinks before it answers, and its thinking counts against a reply limit of 8192 tokens that a request cannot raise. On the questions about rewriting a function it used all of it and sent back nothing, 7 times out of 7, which looked like a model that could not write code. On OpenRouter, a reply that is cut off is now asked for once more with less reasoning; that answered 3 times out of 5.

Docker must be running for real runs. The unit tests do not need it.

## Test yourself

1. Why does `from_env` take the environment as an argument?
2. You set `KULP_PROVIDER=gemini` with only `GROQ_API_KEY`. What happens?
3. A benchmark run sets `as_of`. Why is a comment from before that time, but edited after it, dropped?
4. Why is `RunState` required to survive a round trip through JSON?
5. Why is `repr=False` on the key fields?

<details><summary>Answers</summary>

1. So tests can pass a dictionary and not depend on, or change, your real environment.
2. It stops at start-up with `GEMINI_API_KEY is not set`.
3. The edit may have added the answer, for example "fixed by #9".
4. A run pauses for approval, is saved, and may resume on a different machine.
5. So printing the settings, or a traceback containing them, does not expose secrets.

</details>

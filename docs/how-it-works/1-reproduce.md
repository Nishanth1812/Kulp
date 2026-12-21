# Phase 1: Reproduce the bug

**Goal:** turn one GitHub issue into a test that fails for the reported reason, or say it cannot.

**Built so far:** the foundations (Task 1 of 11).

## The pieces of Phase 1

| Task | Piece | Built |
|---|---|---|
| 1 | Project setup, settings, data models | yes |
| 2 | Reading an issue from GitHub | no |
| 3–4 | Docker sandbox and its MCP server | no |
| 5 | Talking to the model | no |
| 6–8 | Extracting facts, building context, checking tests | no |
| 9–11 | Graph steps, command line, first real run | no |

## Project setup

[pyproject.toml](../../pyproject.toml) describes the project to `uv`, the tool that manages Python and libraries.

- `dependencies` is what the web page needs. The `agent` group adds everything else.
- `[project.scripts]` creates the `kulp` command. It points at `kulp.cli`, which arrives in Task 10, so the command does not work yet.
- `uv.lock` records exact versions, so another machine installs the same ones.
- The code sits in `src/kulp/`. Python cannot import it just because you are in the project folder; `uv sync` installs it into `.venv`.

## Settings

[config.py](../../src/kulp/config.py) reads environment variables into one `Settings` object.

`from_env` does three things in order: it checks the provider is one of the three, looks up that provider's key variable in the `PROVIDERS` table, and fills optional values. A blank value counts as not set, because `.env` files are full of blank lines. Numbers arrive as text, and Pydantic converts them or rejects them.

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
uv run pytest -q           # 20 tests
```

Copy `.env.example` to `.env` and fill it in when a task needs a model (Task 5 onwards). `.env` is ignored by git.

## Problems we hit

None yet. Note for Task 3: Docker Desktop must be running.

## Test yourself

1. Why does `from_env` take the environment as an argument?
2. You set `KULP_PROVIDER=gemini` with only `GROQ_API_KEY`. What happens?
3. Why are the dependencies split into two groups?
4. Why is `RunState` required to survive a round trip through JSON?
5. Why is `repr=False` on the key fields?

<details><summary>Answers</summary>

1. So tests can pass a dictionary and not depend on, or change, your real environment.
2. It stops at start-up with `GEMINI_API_KEY is not set`.
3. The web page needs only three libraries, so hosting it stays small.
4. A run pauses for approval, is saved, and may resume on a different machine.
5. So printing the settings, or a traceback containing them, does not expose secrets.

</details>

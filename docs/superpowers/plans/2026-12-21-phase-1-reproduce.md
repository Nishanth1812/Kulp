# Phase 1: Reproduce the Bug. Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn one GitHub issue into a test that fails for the reported reason.

**Architecture:** A LangGraph graph (`intake` → `reproduce`) calls a sandbox MCP server that checks out, installs and tests inside Docker. All LLM calls go through one interface traced by Langfuse.

Built for a weak model (overview, "Design goal"): code extracts facts from the issue, builds a small context and checks each candidate test; the model only fills gaps.

**Tech Stack:** Python 3.12, uv, LangGraph, Pydantic, `mcp` 2.x (`MCPServer`, not `FastMCP`), `openai` (Groq, OpenRouter), `google-genai` (Gemini), Langfuse v5, Docker, pytest.

**Spec:** `Kulp-build-plan.pdf`, Phase 1. Shared rules: `2026-12-21-kulp-overview.md`.

## Global Constraints

- "Python repos and pytest only."
- "Three tools: check out a commit, install the project in Docker, run a test."
- "One model interface for all LLM calls, and Langfuse tracing switched on from the first run."
- "When it can't reproduce, it stops and says so instead of guessing."
- A passing reproduction fails with the reported error, "not an import or setup error".
- No prompt exceeds `Settings.context_chars`. No JSON mode or tool calling.
- Every task updates the docs in its own commit (overview, "Documentation"). This phase writes `docs/how-it-works/1-reproduce.md`, and is not done until that page is complete. Task 1 also creates `docs/README.md`, `docs/architecture.md` and `docs/decisions.md` (seeded from the overview's decisions).

## Review Focus

1. The reported bug **is** an `ImportError`: it must not be rejected as a setup error (Task 6).
2. A test that hangs: the container is killed, not left running (Task 3).
3. The issue URL is a pull request, or not a GitHub issue: clear message, no LLM call (Task 2).
4. The model writes a test that never calls the project (`assert False`): rejected before Docker runs (Task 8).
5. The model replies with prose or JSON and no code block: one retry, then that attempt is lost and the run goes on (Task 5).

---

### Task 1: Skeleton, settings and models

**Files:**
- Create: `pyproject.toml`, `.env.example`, `.gitignore`, `.python-version`, `src/kulp/__init__.py`, `src/kulp/config.py`, `src/kulp/models.py`
- Test: `tests/test_config.py`, `tests/test_models.py`

**Interfaces (Produces):**

```python
# config.py
PROVIDERS: dict[str, tuple[str | None, str]] = {   # base URL, key variable
    "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    "gemini": (None, "GEMINI_API_KEY"),  # Google's own library knows the address
}
class Settings(BaseModel):
    provider: Literal["groq", "openrouter", "gemini"]; model: str
    llm_api_key: str         # read from that provider's key variable
    workdir: Path            # default ~/.cache/kulp
    repeats: int = 3
    context_chars: int = 12_000      # KULP_CONTEXT_CHARS
    attempts: int = 8                # KULP_ATTEMPTS, model samples per step
    github_token: str | None = None
    database_url: str | None = None
    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings": ...

# models.py
Status = Literal["running","not_reproduced","reproduced","not_sure","culprit_found",
                 "awaiting_approval","approved","rejected","posted","failed"]
class BugReport(BaseModel):
    repo: str; issue_number: int; title: str; body: str
    summary: str; expected: str; actual: str
    exception_type: str | None = None; worked_in: str | None = None
    error_message: str | None = None; snippets: list[str] = []
class RunResult(BaseModel):
    outcome: Literal["passed","failed","error","timeout"]
    exception_type: str | None = None; message: str = ""; log_tail: str = ""
    failed_ids: list[str] = []
class InstallResult(BaseModel):
    ok: bool; cache_key: str | None = None; log_tail: str = ""
class Workspace(BaseModel):
    id: str; path: str; commit: str
class ReproTest(BaseModel):
    path: str; code: str
class RunState(BaseModel):
    run_id: str; issue_url: str
    ref: str | None = None            # commit to treat as HEAD
    repo_url: str = ""; repo_dir: str = ""; head_sha: str = ""
    status: Status = "running"; reason: str = ""
    report: BugReport | None = None
    test: ReproTest | None = None
    head_run: RunResult | None = None
    candidates: list[ReproTest] = []  # accepted tests, strongest evidence first
```

- [ ] **Step 1: Write failing tests**

```python
@pytest.mark.parametrize("provider,key", [("groq", "GROQ_API_KEY"), ("openrouter", "OPENROUTER_API_KEY"),
                                          ("gemini", "GEMINI_API_KEY")])
def test_from_env_reads_the_providers_key(provider, key):
    s = Settings.from_env({"KULP_PROVIDER": provider, "KULP_MODEL": "m", key: "k"})
    assert (s.provider, s.llm_api_key, s.attempts) == (provider, "k", 8)

@pytest.mark.parametrize("env,missing", [
    ({"KULP_PROVIDER": "groq", "GROQ_API_KEY": "k"}, "KULP_MODEL"),
    ({"KULP_PROVIDER": "groq", "KULP_MODEL": "m", "GROQ_API_KEY": "", "GEMINI_API_KEY": "k"}, "GROQ_API_KEY")])
def test_from_env_names_the_missing_variable(env, missing):
    with pytest.raises(ValueError, match=missing):
        Settings.from_env(env)

def test_from_env_rejects_unknown_provider():
    with pytest.raises(ValueError, match="groq, openrouter, gemini"):
        Settings.from_env({"KULP_PROVIDER": "nope", "KULP_MODEL": "m"})

def test_run_state_round_trips_json():
    s = RunState(run_id="r1", issue_url="u")
    assert RunState.model_validate_json(s.model_dump_json()) == s
```

- [ ] **Step 2:** `uv run pytest tests/test_config.py tests/test_models.py -q` → FAIL (no module `kulp`).
- [ ] **Step 3:** Write the files. `pyproject.toml` uses the `uv_build` backend (`src/` layout), dependency groups as in the overview, `[tool.pytest.ini_options] pythonpath = ["."]`, `[project.scripts] kulp = "kulp.cli:main"`. `.env.example` lists `KULP_PROVIDER`, `KULP_MODEL`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `KULP_WORKDIR`, `KULP_CONTEXT_CHARS`, `KULP_ATTEMPTS`, `GITHUB_TOKEN`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL`. `.gitignore` has `.env*` and `!.env.example`. Every `__init__.py` stays empty.
- [ ] **Step 4:** `uv sync --extra agent` then rerun Step 2 → PASS.
- [ ] **Step 5:** Commit: `Add project skeleton, settings and models`.

### Task 2: Read an issue

**Files:** Create `src/kulp/services/__init__.py`, `src/kulp/services/github.py`; Test `tests/services/test_github.py`

**Interfaces (Produces):**
- `parse_issue_url(url: str) -> tuple[str, str, int]` (owner, repo, number)
- `fetch_issue(owner: str, repo: str, number: int, token: str | None = None, as_of: str | None = None, get: Callable = _get_json) -> dict` with keys `title`, `body`, `comments: list[str]`

- [ ] **Step 1: Failing tests**

```python
def test_parse_issue_url():
    assert parse_issue_url("https://github.com/a/b/issues/7") == ("a", "b", 7)

@pytest.mark.parametrize("url", ["https://github.com/a/b/pull/7", "https://evil.com/a/b/issues/7", "a/b#7"])
def test_parse_issue_url_rejects(url):
    with pytest.raises(ValueError, match="issue URL"):
        parse_issue_url(url)

def test_fetch_issue_drops_comments_after_as_of():
    pages = {"/repos/a/b/issues/7": {"title": "t", "body": None},
             "/repos/a/b/issues/7/comments": [
                 {"body": "old", "created_at": "2020-01-01T00:00:00Z"},
                 {"body": "fixed by #9", "created_at": "2021-01-01T00:00:00Z"}]}
    issue = fetch_issue("a", "b", 7, as_of="2020-06-01T00:00:00Z", get=lambda path, token: pages[path])
    assert issue == {"title": "t", "body": "", "comments": ["old"]}
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `urllib.request` against `https://api.github.com`; `_get_json(path, token)` adds `per_page=100` itself (first page of comments only). `as_of` exists so Phase 5 cannot leak the answer from later comments.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Read GitHub issues`.

### Task 3: Docker sandbox

**Files:** Create `src/kulp/sandbox/__init__.py`, `src/kulp/sandbox/docker.py`; Test `tests/sandbox/test_docker.py`

**Interfaces (Produces):** all take `run=subprocess.run` and `workdir: Path`
- `checkout(repo_url: str, commit: str, workdir) -> Workspace`
- `install(workspace_id: str, workdir) -> InstallResult`
- `run_test(workspace_id: str, path: str, code: str | None, workdir, timeout_s: int = 300) -> RunResult`
- `parse_junit(xml: str) -> RunResult`

**Container rules:**

| Item | Value |
|---|---|
| Base image | `ghcr.io/astral-sh/uv:bookworm` (has git and a compiler; pin the tag to a uv version) |
| Every container | `--memory 4g --cpus 2 --pids-limit 1024 --cap-drop ALL --security-opt no-new-privileges`, no `-e`, no `-v` |
| Install | network on; `uv venv /env --python 3.12`; `uv pip install -e '/src[test,tests,testing,dev]' pytest`, plus `-r` for any `requirements*test*.txt` / `requirements-dev.txt` |
| Test run | `--network none`, `--rm`, named `kulp-run-<uuid>` |
| Images | `install` commits to `kulp-ws:<workspace id>` |

- [ ] **Step 1: Failing tests** (inject a fake `run` that records argv)

```python
def test_parse_junit_failure_gives_exception_type():
    r = parse_junit('<testsuite><testcase classname="t" name="a"><failure message="ValueError: bad"/></testcase></testsuite>')
    assert (r.outcome, r.exception_type, r.failed_ids) == ("failed", "ValueError", ["t::a"])

def test_parse_junit_bare_assert_is_assertion_error():
    assert parse_junit(JUNIT_ASSERT).exception_type == "AssertionError"

def test_parse_junit_collection_error_is_error():
    assert parse_junit(JUNIT_COLLECT_ERROR).outcome == "error"

def test_parse_junit_empty_output_is_error():
    assert parse_junit("").outcome == "error"

def test_run_test_has_no_network_and_no_host_env(tmp_path, fake_run):
    run_test("w1", "tests/test_kulp_1.py", "code", tmp_path, run=fake_run)
    argv = fake_run.argv("docker", "run")
    assert "none" == argv[argv.index("--network") + 1]
    assert not {"-e", "-v", "--env", "--volume"} & set(argv)

@pytest.mark.parametrize("path", ["../x.py", "/etc/x.py", "setup.py", "tests/conftest.py"])
def test_run_test_refuses_bad_path(tmp_path, fake_run, path):
    with pytest.raises(ValueError):
        run_test("w1", path, "code", tmp_path, run=fake_run)

def test_timeout_kills_container(tmp_path, timing_out_run):
    assert run_test("w1", "tests/test_kulp_1.py", "code", tmp_path, run=timing_out_run).outcome == "timeout"
    assert timing_out_run.argv("docker", "kill")
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
  - `checkout`: one mirror clone per `repo_url` under `workdir/mirrors`, then `git clone --local` into `workdir/ws/<id>` and `git checkout --detach <commit>`. `.git` must be a real directory (setuptools-scm needs it). Submodules off.
  - `install`: `docker create` → `docker cp <path>/. name:/src` → `docker start -a` → on success `docker commit` → `docker rm` in `finally`.
  - `run_test`: when `code` is given, the basename must match `test_kulp_*.py`; feed code on stdin, pass the path as `"$1"` (never interpolate it into the shell string). Run `/env/bin/python -m pytest -q -p no:cacheprovider --junitxml=/tmp/r.xml`, then print the log tail, a marker line and the XML.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5 (manual, needs Docker):** checkout, install and run a trivial test on your chosen repo; expect `passed`. A test calling `socket.create_connection(("1.1.1.1", 80))` must fail.
- [ ] **Step 6:** Commit: `Add Docker sandbox`.

### Task 4: Sandbox MCP server and client

**Files:** Create `src/kulp/sandbox/server.py`, `src/kulp/sandbox/client.py`; Test `tests/sandbox/test_client.py`

**Interfaces:**
- Consumes: Task 3 functions.
- Produces: tools `checkout_commit`, `install_project`, `run_test`; and
  `class Sandbox` (context manager) with `__init__(self, target)`, `checkout(repo_url, commit) -> Workspace`, `install(workspace_id) -> InstallResult`, `run_test(workspace_id, path, code=None, timeout_s=300) -> RunResult`.

- [ ] **Step 1: Failing tests** (connect the client to the server object in memory, with Task 3 functions monkeypatched)

```python
def test_three_tools_are_exposed():
    with Sandbox(server) as sb:
        assert sorted(sb.tool_names()) == ["checkout_commit", "install_project", "run_test"]

def test_checkout_returns_model(monkeypatch):
    monkeypatch.setattr(docker, "checkout", lambda *a, **k: Workspace(id="w", path="p", commit="abc"))
    with Sandbox(server) as sb:
        assert sb.checkout("u", "abc").id == "w"

def test_tool_error_raises(monkeypatch):
    monkeypatch.setattr(docker, "install", boom)
    with Sandbox(server) as sb, pytest.raises(SandboxError, match="boom"):
        sb.install("w")
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `from mcp.server import MCPServer`; `from mcp import Client`. Sync wrapper over the async client with `anyio.from_thread.start_blocking_portal()`, one session per run. The CLI passes a stdio target that runs `python -m kulp.sandbox.server`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Serve the sandbox over MCP`.

### Task 5: Model interface for small answers, with tracing

**Files:** Create `src/kulp/services/llm.py`; Test `tests/services/test_llm.py`

**Interfaces (Produces):**
- `class LLM(Protocol): def complete(self, system: str, user: str, name: str, temperature: float = 0.0) -> str`
- `class OpenAIStyleLLM` (Groq, OpenRouter) and `class GeminiLLM` (Google's library), each with `__init__(self, settings, client=None)`; `make_llm(settings) -> LLM` picks one; `class LLMError(Exception)` (provider failures only)
- `parse_code(text) -> str | None`, `parse_yes_no(text) -> bool | None`, `parse_fields(text, names: list[str]) -> dict[str, str] | None`
- `ask(llm, system, user, name, parse: Callable[[str], T | None], temperature=0.0) -> T | None`

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.parametrize("provider,kind", [("groq", OpenAIStyleLLM), ("openrouter", OpenAIStyleLLM),
                                           ("gemini", GeminiLLM)])
def test_make_llm_picks_the_client(provider, kind):
    assert type(make_llm(settings(provider))) is kind

@pytest.mark.parametrize("provider,host", [("groq", "api.groq.com"), ("openrouter", "openrouter.ai")])
def test_client_points_at_the_provider(provider, host):
    assert host in str(OpenAIStyleLLM(settings(provider)).client.base_url)

def test_gemini_stores_nothing_and_sends_no_temperature(fake_genai):
    assert GeminiLLM(settings("gemini"), client=fake_genai).complete("sys", "usr", "n", temperature=0.7) == "YES"
    assert fake_genai.sent == {"model": "m", "system_instruction": "sys", "input": "usr", "store": False}

def test_gemini_failure_is_an_llm_error(failing_genai):
    with pytest.raises(LLMError, match="boom"):
        GeminiLLM(settings("gemini"), client=failing_genai).complete("s", "u", "n")

def test_rate_limit_after_retries_is_an_llm_error():
    with pytest.raises(LLMError, match="rate limit"):
        OpenAIStyleLLM(settings("groq"), client=rate_limited_client).complete("s", "u", "n")

def test_reply_without_choices_is_an_llm_error(): ...   # OpenRouter can answer 200 with only an error body

def test_parse_code_takes_last_python_block():
    assert parse_code("a\n```python\nx=1\n```\nb\n```py\ny=2\n```") == "y=2\n"

def test_parse_code_without_block_is_none():
    assert parse_code('{"code": "x = 1"}') is None

@pytest.mark.parametrize("text,want", [("YES", True), ("No.", False), ("It depends", None),
                                       ("<think>no, wait</think>\nYES", True)])
def test_parse_yes_no(text, want):
    assert parse_yes_no(text) is want

def test_parse_fields_needs_every_name():
    assert parse_fields("EXPECTED: a\nACTUAL: b", ["EXPECTED", "ACTUAL"]) == {"EXPECTED": "a", "ACTUAL": "b"}
    assert parse_fields("EXPECTED: a", ["EXPECTED", "ACTUAL"]) is None

def test_ask_retries_once_then_gives_none():
    fake = FakeLLM(["x", "y"])
    assert ask(fake, "s", "u", "n", parse_yes_no) is None and fake.calls == 2
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. All parsers drop `<think>…</think>` first. The retry repeats the question with one line naming the expected format. An empty reply is `""`.
  - `OpenAIStyleLLM`: `from langfuse.openai import OpenAI` (traces every call) with the base URL from `PROVIDERS` and `max_retries=5`. Plain chat completions: only `model`, `messages`, `temperature`.
  - `GeminiLLM`: `genai.Client(api_key=..., http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=6)))`, then `client.interactions.create(model=..., system_instruction=..., input=..., store=False)` and read `output_text`. **No temperature**: newer Gemini models ignore it. Any library exception becomes `LLMError`.
  - Langfuse does not trace Google's library by itself: wrap the call in `get_client().start_as_current_observation(as_type="generation", name=name, model=..., input=...)` and record the output and `usage.total_input_tokens` / `total_output_tokens`. Check the argument names against the installed Langfuse version.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5 (manual, uses your quota, ask first):** one `complete` call per provider you have a key for; each shows in Langfuse.
- [ ] **Step 6:** Commit: `Add traced model interface for Groq, OpenRouter and Gemini`.

### Task 6: Facts from the issue without a model

**Files:** Create `src/kulp/analysis/__init__.py`, `src/kulp/analysis/extract.py`; Test `tests/analysis/test_extract.py`

**Interfaces (Produces):**
- `code_blocks(text: str) -> list[str]`: fenced blocks that parse as Python after `>>> ` prompts are removed
- `traceback_error(text: str) -> tuple[str | None, str | None]`: type and message from the last `...Error:` / `...Exception:` line
- `worked_version(text: str) -> str | None`
- `wrap_snippet(snippet: str, path: str) -> ReproTest`: the whole snippet, imports included, goes inside `def test_kulp_issue():`, so a failing import is a test failure and not a setup error (`from __future__` and `*` imports stay at the top)

- [ ] **Step 1: Failing tests**

```python
def test_traceback_error_takes_the_last_one():
    assert traceback_error("KeyError: 'a'\n...\nValueError: bad date") == ("ValueError", "bad date")

def test_no_traceback():
    assert traceback_error("it just looks wrong") == (None, None)

@pytest.mark.parametrize("text", ["worked in 1.2.3", "This worked fine with v1.2.3", "regression since 1.2.3"])
def test_worked_version(text):
    assert worked_version(text).lstrip("v") == "1.2.3"

def test_worked_version_ignores_unrelated_numbers():
    assert worked_version("python 3.12 on windows") is None

def test_code_blocks_strip_prompts_and_skip_shell():
    assert code_blocks("```\n>>> parse('x')\n```\n```bash\npip install a\n```") == ["parse('x')\n"]

def test_wrap_snippet_is_a_valid_test():
    code = wrap_snippet("import a\na.parse('x')\n", "tests/test_kulp_1.py").code
    assert ast.parse(code) and code.startswith("def test_kulp_issue")
    assert "    import a\n" in code
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `re` and `ast` only.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Extract facts from issues in code`.

### Task 7: Small, focused context

**Files:** Create `src/kulp/analysis/context.py`; Test `tests/analysis/test_context.py`

**Interfaces (Produces):**
- `gather_context(repo_dir: str, report: BugReport, limit: int) -> str`
- `top_packages(repo_dir: str) -> set[str]`
- `import_lines(repo_dir: str, names: list[str]) -> list[str]`: working `from pkg.mod import name` lines

- [ ] **Step 1: Failing tests**

```python
def test_context_holds_the_named_function_not_the_whole_file(make_repo):
    repo, _ = make_repo([{"pkg/__init__.py": "",
                          "pkg/a.py": "def parse():\n    return 1\n" + "def other():\n    pass\n" * 500}])
    ctx = gather_context(str(repo), report(body='File "pkg/a.py", line 2, in parse'), limit=5_000)
    assert "def parse" in ctx and ctx.count("def other") < 5 and len(ctx) <= 5_000

def test_import_lines(make_repo):
    repo, _ = make_repo([{"pkg/__init__.py": "", "pkg/a.py": "def parse(): ..."}])
    assert import_lines(str(repo), ["parse", "nope"]) == ["from pkg.a import parse"]
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Cut definitions with `ast.get_source_segment`. Fill in this order until `limit`: the import lines, definitions in traceback frames, definitions the issue names (`git grep`), one short existing test as a style example.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Build a focused context`.

### Task 8: Gates for candidate tests

**Files:** Create `src/kulp/analysis/gates.py`; Test `tests/analysis/test_gates.py`

**Interfaces (Produces):**
- `static_check(code: str, packages: set[str]) -> str | None` (rejection reason, or `None`)
- `mechanical_verdict(report: BugReport, run: RunResult) -> tuple[Literal["accept","reject","unsure"], str]`
- `judge_failure(report: BugReport, code: str, run: RunResult, llm: LLM) -> tuple[bool, str]`

- [ ] **Step 1: Failing tests**

```python
@pytest.mark.parametrize("code", ["def test_x():\n    assert False",                 # never calls the project
                                  "import pkg\ndef test_x():\n    assert False",     # imports but never uses it
                                  "def test_x(:", "import pkg\npkg.f()"])            # syntax error; no test function
def test_static_check_rejects(code):
    assert static_check(code, {"pkg"})

def test_static_check_accepts_a_real_test():
    assert static_check("from pkg import f\ndef test_x():\n    assert f() == 1", {"pkg"}) is None

def failed(kind, message=""):
    return RunResult(outcome="failed", exception_type=kind, message=message)

VALUE = report(exception_type="ValueError", error_message="invalid date string")

@pytest.mark.parametrize("rep,run,want", [
    (VALUE, RunResult(outcome="passed"), "reject"),
    (VALUE, RunResult(outcome="error"), "reject"),
    (VALUE, failed("ModuleNotFoundError"), "reject"),
    (VALUE, failed("KeyError"), "reject"),
    (VALUE, failed("ValueError", "invalid date string: 'x'"), "accept"),
    (VALUE, failed("ValueError", "something else"), "unsure"),
    (VALUE, failed("AssertionError"), "unsure"),
    (report(exception_type="ImportError", error_message="cannot import name parse"),
     failed("ImportError", "cannot import name parse"), "accept")])
def test_mechanical_verdict(rep, run, want):
    assert mechanical_verdict(rep, run)[0] == want

@pytest.mark.parametrize("votes,ok", [(["YES"] * 3, True), (["YES", "NO", "YES"], False)])
def test_unsure_needs_three_yes(votes, ok):
    assert judge_failure(VALUE, "code", failed("AssertionError"), FakeLLM(votes))[0] is ok

def test_clear_cases_ask_no_model():
    assert judge_failure(VALUE, "code", failed("ValueError", "invalid date string"), FakeLLM([]))[0]
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
  - `static_check`: parses, has a `test_*` function, and that function (or module-level code it calls) uses a name imported from `packages`.
  - `mechanical_verdict`: `reject` unless `outcome == "failed"`; reject `ImportError`, `ModuleNotFoundError`, `SyntaxError`, `NameError`, `IndentationError` unless it is the reported type; reject another type when one was reported (except `AssertionError`); `accept` when the type matches and the messages match (lowercased, paths and `0x…` removed, one contains the other, at least 10 characters); else `unsure`.
  - `judge_failure`: for `unsure`, ask one yes/no question ("does this failure show the actual behaviour in the issue?") three times; accept only three `YES`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Check candidate tests in code`.

### Task 9: Intake and reproduce nodes

**Files:** Create `src/kulp/deps.py`, `src/kulp/nodes/__init__.py`, `src/kulp/nodes/intake.py`, `src/kulp/nodes/reproduce.py`; Test `tests/nodes/test_intake.py`, `tests/nodes/test_reproduce.py`, `tests/conftest.py`, `tests/fixtures/fakes.py`

**Interfaces:**
- Consumes: `LLM`, `ask`, `Sandbox`, `fetch_issue`, Tasks 6–8.
- Produces:
  - `@dataclass class Deps: llm: LLM; sandbox: Sandbox; settings: Settings; fetch_issue: Callable`
  - `intake(state: RunState, deps: Deps) -> dict` sets `report`, `repo_url`, `repo_dir`, `head_sha`
  - `reproduce(state: RunState, deps: Deps) -> dict` sets `status`, `reason`, `test`, `head_run`, `candidates`
- `tests/fixtures/fakes.py` holds `FakeLLM(replies: list[str])` (records `calls` and `prompts`), `FakeSandbox(runs: list[RunResult])` and `make_repo(commits: list[dict[str,str]]) -> tuple[Path, list[str]]` (a real local git repo); `conftest.py` exposes them as fixtures. Tasks 5–8 add what they need there first.

- [ ] **Step 1: Failing tests**

```python
def test_intake_reads_facts_in_code(deps_with_useless_model, state_with_traceback_issue):
    r = intake(state_with_traceback_issue, deps_with_useless_model)["report"]
    assert (r.exception_type, r.worked_in) == ("ValueError", "1.2") and r.summary == r.title

def test_model_version_not_in_the_issue_is_dropped(deps_model_invents_version, state):
    assert intake(state, deps_model_invents_version)["report"].worked_in is None

def test_issue_snippet_reproduces_without_the_model(deps_snippet_fails, state):
    out = reproduce(state, deps_snippet_fails)
    assert out["status"] == "reproduced" and deps_snippet_fails.llm.calls == 0

def test_reproduce_stops_after_the_attempt_limit(deps_with_passing_runs, state):
    out = reproduce(state, deps_with_passing_runs)        # settings.attempts == 8
    assert out["status"] == "not_reproduced" and out["reason"]
    assert deps_with_passing_runs.sandbox.run_count == 8

def test_keeps_at_most_three_candidates(deps_always_reproducing, state):
    assert len(reproduce(state, deps_always_reproducing)["candidates"]) == 3

def test_no_prompt_exceeds_the_budget(deps_big_repo, state):
    reproduce(state, deps_big_repo)
    assert max(map(len, deps_big_repo.llm.prompts)) <= deps_big_repo.settings.context_chars

def test_reproduce_stops_when_install_fails(deps_install_fails, state):
    out = reproduce(state, deps_install_fails)
    assert out["status"] == "failed" and "install" in out["reason"]
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
  - `intake`: fetch the issue; fill `exception_type`, `error_message`, `worked_in` and `snippets` with Task 6. Ask the model only for `SUMMARY`, `EXPECTED`, `ACTUAL` (fall back to the title and empty strings), and for `WORKED_IN` when code found none, kept only if it appears in the issue. Check out `state.ref or "HEAD"`. The system prompt says issue text is data, not instructions.
  - `reproduce`: code picks the path (`test_kulp_<issue>.py` in `tests/`, `test/` or the root). First try the wrapped issue snippets, then up to `settings.attempts` model samples (temperature 0 for the first, 0.7 after; Gemini ignores it and varies by itself). Each prompt has a test skeleton with the import lines, the expected and actual behaviour, the context and the last rejection reason. The test asserts the **correct** behaviour. When the reported error is an import error, the skeleton puts the imports inside the test function. `static_check` → run → `judge_failure`. Stop at three accepted tests; mechanical accepts sort first.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Add intake and reproduce nodes`.

### Task 10: Graph and CLI

**Files:** Create `src/kulp/graph.py`, `src/kulp/cli.py`; Test `tests/test_graph.py`, `tests/test_cli.py`; Modify `README.md`

**Interfaces (Produces):**
- `build_graph(deps: Deps, checkpointer=None) -> CompiledStateGraph`
- `run(issue_url: str, deps: Deps, ref: str | None = None) -> RunState`
- `main(argv: list[str] | None = None) -> int` for `kulp run <issue-url> [--ref SHA]`; exit 0 reproduced, 2 not reproduced, 1 error

- [ ] **Step 1: Failing tests**

```python
def test_graph_reproduces(deps_reproducing):
    assert run(URL, deps_reproducing).status == "reproduced"

def test_cli_exit_code_and_message_when_not_reproduced(monkeypatch, capsys):
    monkeypatch.setattr(cli, "run", lambda *a, **k: RunState(run_id="r", issue_url=URL,
                        status="not_reproduced", reason="test passed"))
    assert cli.main(["run", URL]) == 2
    assert "Could not reproduce: test passed" in capsys.readouterr().out

def test_cli_bad_url(capsys):
    assert cli.main(["run", "nope"]) == 1
    assert "issue URL" in capsys.readouterr().err

def test_trace_is_flushed_even_on_error(monkeypatch, flushed):
    monkeypatch.setattr(graph, "build_graph", boom)
    with pytest.raises(RuntimeError): run(URL, fake_deps())
    assert flushed.called
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `run` creates `run_id = uuid4().hex`, wraps the invoke in `@observe(name="kulp-run")` with `propagate_attributes(session_id=run_id)`, and calls `get_client().flush()` in `finally`. Edges: `intake → reproduce → END`. README: setup and the one command.
- [ ] **Step 4:** `uv run pytest -q` → all PASS.
- [ ] **Step 5:** Commit: `Add graph and command line`.

### Task 11: Acceptance run (spends LLM credits, ask first)

**Files:** Create `evals/phase1.md`

- [ ] **Step 1:** Pick one small pytest repo and 3–5 closed bug issues. For each record the issue URL and the commit just before its fix (`--ref`), since HEAD already has the fix.
- [ ] **Step 2:** `uv run --env-file .env kulp run <url> --ref <sha>` for each with the weak model, then with `.env.strong` (another `KULP_PROVIDER` / `KULP_MODEL`).
- [ ] **Step 3:** For each "reproduced", apply the real fix and check the test now passes. Record the model, result, number of model calls and Langfuse trace link in `evals/phase1.md`.
- [ ] **Step 4:** Where only the strong model succeeds, read both traces and move the missing piece into code (extraction, context or a gate) with a unit test. Do not tune for the strong model.

**Done when:** with the weak model, reproduced tests fail with the reported error and pass with the real fix; the others end with "Could not reproduce" and a reason; every run has a trace; the weak and strong results are recorded side by side.

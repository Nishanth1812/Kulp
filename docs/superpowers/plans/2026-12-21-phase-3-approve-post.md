# Phase 3: Fix, Approve, Post. Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A maintainer sees the evidence and approves before anything reaches GitHub.

**Architecture:** `explain_fix → publish_review → approve (interrupt) → post`. State is checkpointed in Postgres; a `runs` table is all the web page reads and writes.

**Tech Stack:** `PostgresSaver`, LangGraph `interrupt`/`Command`, Flask, GitHub MCP server.

**Spec:** `Kulp-build-plan.pdf`, Phase 3.

## Global Constraints

- "Writes a fix on HEAD, runs the new test and the existing suite."
- "The comment or draft PR appears on GitHub only after approval."
- A run "pauses at approval, survives a restart, and resumes when you click Approve".
- Everything `post` needs is in the state. It must work on a machine that has no workspace (Phase 4 depends on this).
- `interrupt()` re-runs its node from the top on resume: nothing before it may write anything.
- Every task updates the docs in its own commit (overview, "Documentation"). This phase writes `docs/how-it-works/3-fix-approve-post.md`, and is not done until that page is complete.

## Review Focus

1. Approve clicked twice, or resume run twice: exactly one comment and one PR (Tasks 3, 6).
2. The default branch changed a file the fix touches: no PR, comment carries the diff (Task 6).
3. The model "fixes" the bug by editing the test or `.github/`: rejected (Task 1).
4. Model text containing `@name` or triple backticks: no notifications, no broken markdown (Task 6).
5. The database connection drops during a long run (Task 2).

---

### Task 1: Explain and fix

Built for a weak model: git supplies the file and line citations, the model rewrites one function at a time, and a tested revert of the culprit is the fallback.

**Files:** Create `src/kulp/analysis/patch.py` (`changed_definitions`, `replace_definition`, `revert_fix`), `src/kulp/nodes/fix.py` (`explain_fix`); Modify `src/kulp/models.py`, `src/kulp/sandbox/docker.py`; Test `tests/analysis/test_patch.py` (those three functions), `tests/nodes/test_fix.py` (the rest)

**Interfaces (Produces):**
- `class Fix(BaseModel): files: dict[str, str]; diff: str; source: Literal["model","revert"]` (full new contents)
- `changed_definitions(repo_dir: str, head: str, culprit: str) -> list[tuple[str, str, int]]` (path, qualified name, line on HEAD)
- `replace_definition(repo_dir: str, path: str, name: str, new_source: str) -> Fix` raises `ValueError`
- `revert_fix(repo_dir: str, head: str, revert_sha: str) -> Fix | None` (source files only; no tests, no `.github/`)
- `explain_fix(state: RunState, deps: Deps) -> dict`
- `RunState` gains `explanation: str = ""`, `fix: Fix | None = None`, `test_after: RunResult | None = None`, `suite_note: str = ""`, all set by `explain_fix`

- [ ] **Step 1: Failing tests**

```python
def test_replace_definition_swaps_one_method_and_keeps_the_rest(make_repo): ...
@pytest.mark.parametrize("path,name,src", [
    ("a.py", "missing", "def missing(): ..."), ("a.py", "f", "def g(): ..."), ("a.py", "f", "def f(:"),
    ("../a.py", "f", "def f(): ..."), ("tests/test_a.py", "f", "def f(): ..."),
    (".github/scripts/x.py", "f", "def f(): ...")])
def test_replace_definition_rejects(repo, path, name, src):
    with pytest.raises(ValueError): replace_definition(repo, path, name, src)

def test_citations_come_from_git_not_the_model(deps_model_cites_wrong_line): ...
def test_model_fix_preferred_when_it_passes(deps): ...              # fix.source == "model"
def test_revert_offered_when_no_model_fix_passes(deps_useless_model):
    assert explain_fix(state, deps_useless_model)["fix"].source == "revert"
def test_revert_leaves_the_culprits_tests_alone(culprit_that_added_a_test): ...
def test_pre_existing_suite_failures_are_allowed(deps): ...
def test_no_fix_when_every_candidate_adds_a_failure(deps_new_failure): ...
def test_unrunnable_suite_means_no_fix_and_says_so(deps_suite_errors): ...
def test_unusable_explanation_falls_back_to_a_template(deps_useless_model): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
  - Explanation: citations are `path:line` from `changed_definitions`. Ask the model for at most three sentences about the culprit diff (within `context_chars`); if unusable, write "Commit <sha> changed <names>."
  - Run the suite once on clean HEAD (`run_test(ws, ".", code=None, timeout_s=1800)`).
  - Model candidates: up to `settings.attempts` samples, rotating through the changed definitions; each prompt holds that function, its part of the culprit diff, the test and the failure, and asks for the whole new function in one code block.
  - Each candidate: fresh checkout → apply → install → new test → suite. Accept only if the test passes and `after.failed_ids - before.failed_ids` is empty. First accepted wins.
  - If none passes, verify `revert_fix` the same way. If that fails too, no fix. No new MCP tool.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Explain the culprit and write a tested fix`.

### Task 2: Run store and checkpointer

**Files:** Create `src/kulp/services/store.py`; Modify `src/kulp/graph.py`, `src/kulp/cli.py`, `src/kulp/models.py`; Test `tests/services/test_store.py`, `tests/test_graph.py`

**Interfaces (Produces):**

```python
# models.py (pydantic only, safe for the web app to import)
class Decision(BaseModel):
    action: Literal["approve", "reject"]; comment: str; open_pr: bool = False
# store.py
class Store:                      # one psycopg connection per call, imports nothing from the agent extra
    def __init__(self, database_url: str): ...
    def create_schema(self) -> None
    def publish(self, run_id: str, payload: dict) -> None        # insert, status awaiting_approval, never overwrites
    def get(self, run_id: str) -> dict | None                    # {id, status, payload, decision, url}
    def save_comment(self, run_id: str, comment: str) -> bool    # only while awaiting_approval
    def decide(self, run_id: str, d: Decision) -> bool           # atomic; False if already decided
    def reopen(self, run_id: str) -> None                        # back to awaiting_approval
    def mark(self, run_id: str, status: str, url: str = "") -> None
# graph.py
def open_checkpointer(database_url: str) -> ContextManager[PostgresSaver]
```

`MemoryStore` in `tests/fixtures/fakes.py` implements the same methods for tests.

- [ ] **Step 1: Failing tests** (fake connection recording SQL, plus `InMemorySaver`)

```python
def test_decide_is_guarded_by_status(fake_conn):
    Store(...).decide("r", Decision(action="approve", comment="c"))
    assert "WHERE id = %s AND status = 'awaiting_approval'" in fake_conn.sql
def test_publish_does_not_overwrite(fake_conn): ...     # "ON CONFLICT (id) DO NOTHING"
def test_state_survives_checkpoint_round_trip(): ...    # RunState with Culprit, Fix, RunResult
def test_checkpointer_pool_checks_connections(monkeypatch): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Table `kulp_runs(id text primary key, status text, payload jsonb, decision jsonb, url text, created_at timestamptz default now())`. Pool: `ConnectionPool(url, check=ConnectionPool.check_connection, kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row})`. Add `kulp db-setup` (runs `saver.setup()` and `create_schema()`). `thread_id` = `run_id`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5 (manual, you start Postgres):** `kulp db-setup` twice; both succeed.
- [ ] **Step 6:** Commit: `Persist runs in Postgres`.

### Task 3: Approval interrupt and resume

**Files:** Create `src/kulp/nodes/approve.py`; Modify `src/kulp/graph.py`, `src/kulp/cli.py`, `src/kulp/deps.py`; Test `tests/nodes/test_approve.py`

**Interfaces (Produces):**
- `Deps` gains `store: Store`
- `RunState` gains `decision: Decision | None = None`, `posted_url: str = ""`
- `publish_review(state, deps) -> dict` (status `awaiting_approval`, payload: repo, issue number, test, run results, culprit, explanation, fix diff, draft comment)
- `approve(state) -> dict` (calls `interrupt({"run_id": state.run_id})`, sets `decision`)
- `resume(run_id: str, deps: Deps) -> RunState`; CLI `kulp resume <run-id>`

- [ ] **Step 1: Failing tests** (`InMemorySaver`, `MemoryStore`)

```python
def test_run_pauses_at_approval(deps): ...                      # status awaiting_approval, post not called
def test_resume_without_approval_does_nothing(deps):
    run_id = run(URL, deps).run_id
    with pytest.raises(ValueError, match="not approved"): resume(run_id, deps)
def test_resume_after_approve_posts_once(deps): ...
def test_second_resume_is_a_no_op(deps): ...
def test_resume_after_crash_in_post_finishes(deps_post_fails_once): ...
def test_reject_ends_without_posting(deps): ...
def test_not_sure_still_asks_approval_without_fix(deps_not_sure): ...
def test_not_reproduced_creates_no_review(deps_not_reproducing): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `resume` reads the decision **from the store**, never from its caller. If the thread has a pending interrupt, `invoke(Command(resume=decision))`; else `invoke(None)` to finish an interrupted `post`. Routing: `culprit_found` → `explain_fix`; `not_sure` → `publish_review`; `not_reproduced`/`failed` → END.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Pause for approval`.

### Task 4: Review page

**Files:** Create `src/kulp/web/__init__.py`, `app.py`, `templates/login.html`, `templates/run.html`; Modify `src/kulp/cli.py`, `.env.example` (`KULP_WEB_PASSWORD`, `KULP_SECRET_KEY`, `KULP_WEB_URL`, `DATABASE_URL`); Test `tests/web/test_app.py`

**Interfaces (Produces):**
- `create_app(store, resume: Callable[[str], None], password: str, secret_key: str) -> Flask`
- Routes: `GET|POST /login`, `GET /runs/<run_id>`, `POST /runs/<run_id>/decision` (fields `csrf`, `action` = `approve|edit|reject`, `comment`, `open_pr`)
- `kulp serve` runs it locally with a resume that calls `kulp.graph` in a background thread

- [ ] **Step 1: Failing tests**

```python
def test_logged_out_is_redirected_and_sees_nothing(client): ...
def test_wrong_password_is_refused(client): ...
def test_page_shows_test_culprit_results_and_fix(logged_in): ...
def test_post_without_csrf_token_is_400(logged_in): ...
def test_approve_saves_edited_comment_and_resumes_once(logged_in, store, resumed): ...
def test_second_approve_is_409_and_does_not_resume(logged_in, resumed): ...
def test_edit_saves_without_resuming(logged_in, store, resumed): ...
def test_issue_text_is_escaped(logged_in):          # payload title "<script>x</script>"
    assert b"<script>x" not in logged_in.get("/runs/r").data
def test_unknown_run_is_404(logged_in): ...
def test_importing_app_does_not_load_agent_packages(): ...  # subprocess: "langgraph" not in sys.modules
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `hmac.compare_digest` for password and CSRF; session cookie `Secure` (off only on localhost), `HttpOnly`, `SameSite=Lax`; Jinja autoescaping, never `|safe`. Labelled textarea and three real buttons. `# shortcut: no login rate limit, use a 20+ character random password; add a limiter if the page gets more users`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Add the review page`.

### Task 5: GitHub MCP client

**Files:** Create `src/kulp/services/github_mcp.py`; Test `tests/services/test_github_mcp.py`

**Interfaces (Produces):** `class GitHub` (context manager) with `__init__(self, target)`, `comments(repo, number) -> list[dict]`, `comment(repo, number, body) -> str`, `create_branch(repo, branch)`, `push_files(repo, branch, files: dict[str,str], message)`, `open_draft_pr(repo, title, body, head, base) -> str`

- [ ] **Step 1: Failing tests** against a fake `MCPServer` defining `issue_read`, `add_issue_comment`, `create_branch`, `push_files`, `create_pull_request`

```python
def test_draft_pr_is_always_draft(fake_server): ...     # recorded draft is True
def test_create_branch_already_exists_is_ok(fake_server): ...
def test_tool_error_raises(fake_server): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Production target: stdio `docker run -i --rm -e GITHUB_PERSONAL_ACCESS_TOKEN -e GITHUB_TOOLS=<the five> ghcr.io/github/github-mcp-server:v1.12.2` (check for a newer release and pin that). Token: fine-grained, this repo only, Contents, Issues and Pull requests read/write.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5 (manual):** list tools on the real image; names and arguments match the fake.
- [ ] **Step 6:** Commit: `Talk to GitHub over MCP`.

### Task 6: Post node

**Files:** Create `src/kulp/nodes/post.py`; Modify `src/kulp/services/github.py`, `src/kulp/graph.py`; Test `tests/nodes/test_post.py`

**Interfaces (Produces):**
- `changed_files(repo: str, base: str, head: str, token) -> list[str]` in `services/github.py`
- `safe_markdown(text: str) -> str`, `render_comment(state: RunState) -> str`
- `post(state, deps) -> dict` (sets `status` `posted`/`rejected`, `posted_url`)

- [ ] **Step 1: Failing tests**

```python
def test_no_github_call_without_approval(fake_github): ...         # reject and missing decision
def test_comment_has_run_marker_and_approved_text(fake_github): ...  # "<!-- kulp-run:r1 -->"
def test_revert_fix_is_labelled_as_a_revert(): ...                  # render_comment names the culprit sha
def test_existing_marker_means_no_second_comment(fake_github): ...
def test_draft_pr_contains_fix_and_test(fake_github): ...
def test_stale_base_skips_pr_and_includes_diff(fake_github):
    out = post(state_open_pr, deps_touched_file_changed)
    assert not fake_github.prs and "```diff" in fake_github.comments_sent[0]
def test_mentions_are_neutralised():
    assert safe_markdown("cc @octocat") == "cc `@octocat`"
def test_code_with_backticks_stays_fenced(): ...   # fence longer than any run inside
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Branch `kulp/issue-<n>-<run_id[:8]>`. PR only when `decision.open_pr`, a fix exists and no touched file changed since `head_sha`. Finish with `store.mark`.
- [ ] **Step 4:** `uv run pytest -q` → PASS.
- [ ] **Step 5:** Commit: `Post the approved result`.

### Task 7: Acceptance run on a test repo (ask first)

- [ ] **Step 1:** `kulp run <issue>` on a test repo with a planted regression; confirm it stops at approval and GitHub shows nothing.
- [ ] **Step 2:** Stop every Kulp process, run `kulp serve`, open the run, click Approve.
- [ ] **Step 3:** Exactly one comment or draft PR appears. Click Approve again from an old tab: refused.
- [ ] **Step 4:** Take screenshots of the page for the README.

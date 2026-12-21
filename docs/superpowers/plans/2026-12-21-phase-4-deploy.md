# Phase 4: Deploy for Free. Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run Kulp with no server of your own.

**Architecture:** The demo repo holds two workflows that check out Kulp. One runs until approval and exits. The Vercel page sends `repository_dispatch`, and the second resumes from Neon.

**Tech Stack:** GitHub Actions, Neon Free, Langfuse Cloud Hobby, Vercel Hobby (Python runtime).

**Spec:** `Kulp-build-plan.pdf`, Phase 4.

## Global Constraints

- "An issue label starts a GitHub Actions job that runs until the approval step, then ends."
- "`repository_dispatch` from the Flask page starts a job that resumes from the checkpoint."
- "Keys in GitHub Actions secrets and Vercel environment variables; sandbox containers get none."
- On a public repo, job logs and summaries are public: no secret or token-bearing link in them.
- Nothing from the issue is ever placed inside a `run:` script with `${{ }}`.
- Every task updates the docs in its own commit (overview, "Documentation"). This phase writes `docs/how-it-works/4-deploy.md`, and is not done until that page is complete.

## Review Focus

1. The dispatch call fails after Approve: the run returns to "awaiting approval" (Task 1).
2. A forged or hand-sent dispatch: nothing is posted unless the database says approved (Task 2).
3. The label is removed and added again while a job runs: one job per issue at a time (Task 2).
4. A label other than `kulp`: nothing runs (Task 2).
5. The first request after Neon has been idle (Task 3).

---

### Task 1: Dispatch from the page

**Files:** Create `src/kulp/web/dispatch.py`; Modify `src/kulp/web/app.py`, `.env.example` (`KULP_DISPATCH_REPO`, `KULP_DISPATCH_TOKEN`); Test `tests/web/test_dispatch.py`, `tests/web/test_app.py`

**Interfaces (Produces):**
- `dispatch_resume(repo: str, token: str, run_id: str, send=urllib.request.urlopen) -> None`
- Module-level `app` in `src/kulp/web/app.py`, built from env: dispatches when `KULP_DISPATCH_REPO` is set

- [ ] **Step 1: Failing tests**

```python
def test_dispatch_payload(fake_send):
    dispatch_resume("o/r", "t", "abc", send=fake_send)
    assert fake_send.url == "https://api.github.com/repos/o/r/dispatches"
    assert fake_send.json == {"event_type": "kulp-resume", "client_payload": {"run_id": "abc"}}
def test_dispatch_error_reopens_run(logged_in_failing_resume, store):
    r = approve(logged_in_failing_resume, "r")
    assert r.status_code == 502 and store.get("r")["status"] == "awaiting_approval"
def test_token_never_appears_in_error_page(logged_in_failing_resume): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Only the run id travels in the dispatch; the decision stays in the database. In the app, `store.reopen(run_id)` on any dispatch error.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Resume runs through repository dispatch`.

### Task 2: Workflows

**Files:** Create `deploy/workflows/kulp-run.yml`, `deploy/workflows/kulp-resume.yml`; Modify `src/kulp/cli.py`; Test `tests/test_workflows.py`, `tests/test_cli.py`

**Interfaces:**
- Produces: CLI writes `[Review this run](<KULP_WEB_URL>/runs/<run_id>)` to `$GITHUB_STEP_SUMMARY` when set; `kulp resume` rejects a run id that is not a UUID hex.

| | `kulp-run.yml` | `kulp-resume.yml` |
|---|---|---|
| Trigger | `issues: [labeled]`, `if: github.event.label.name == 'kulp'` | `repository_dispatch: [kulp-resume]` |
| Concurrency | `kulp-issue-<number>` | `kulp-run-<run_id>` |
| Timeout | 90 min | 15 min |
| Command | `uv run kulp run "$ISSUE_URL"` | `uv run kulp resume "$RUN_ID"` |

Both: `permissions: contents: read`; `actions/checkout` of `${{ vars.KULP_REPO }}` at a fixed tag; `astral-sh/setup-uv`; `uv sync --extra agent --frozen`; third-party actions pinned to commit SHAs; inputs passed through `env:`. Secrets: `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY` (only the one in use needs a value), Langfuse keys, `DATABASE_URL`, `KULP_GITHUB_TOKEN`. Repository variables: `KULP_PROVIDER`, `KULP_MODEL`, and optionally `KULP_CONTEXT_CHARS`, `KULP_ATTEMPTS`.

- [ ] **Step 1: Failing tests** (read the YAML as text, no new dependency)

```python
def test_no_expression_inside_run_blocks():
    for text in workflows():
        assert not any("${{" in line for line in run_block_lines(text))
def test_only_kulp_label_triggers(): ...
def test_both_have_concurrency_and_timeout(): ...
def test_cli_writes_summary_link(tmp_path, monkeypatch): ...
def test_cli_rejects_bad_run_id(): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Write the workflows and CLI changes. Environment images are rebuilt on every job. `# shortcut: no image cache between jobs, add one if runs exceed the timeout`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Add the GitHub Actions workflows`.

### Task 3: Hosted services and Vercel

**Files:** Create `app.py`, `deploy/README.md`, `vercel.json`; Test `tests/test_packaging.py`

- [ ] **Step 1: Failing test**

```python
def test_vercel_installs_only_web_dependencies():
    project = tomllib.loads(Path("pyproject.toml").read_text())
    names = {d.split("[")[0].split(">")[0] for d in project["project"]["dependencies"]}
    assert names == {"flask", "psycopg", "pydantic"}

def test_root_entry_point_exposes_the_flask_app(web_env):
    assert isinstance(runpy.run_path("app.py")["app"], Flask)
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `app.py` adds `src/` to `sys.path` and imports `app` from `kulp.web.app`, so it works whether or not Vercel installs the package. `vercel.json` excludes `tests/`, `bench/`, `evals/`, `docs/`. `deploy/README.md` gives the steps in order:
  1. Neon project; copy the pooled connection string (`sslmode=require`); run `uv run kulp db-setup` once.
  2. Langfuse Cloud project; copy its three variables.
  3. Demo repo: copy both workflows to the **default branch**, add secrets and `KULP_REPO`, `KULP_WEB_URL` variables, create the `kulp` label.
  4. Vercel: import the Kulp repo; set `DATABASE_URL`, `KULP_WEB_PASSWORD`, `KULP_SECRET_KEY`, `KULP_DISPATCH_REPO`, `KULP_DISPATCH_TOKEN` for **Production only**.
  5. Dispatch token: fine-grained, demo repo only, Contents read/write.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Configure deployment`.

### Task 4: End-to-end check and demo (you deploy, or ask)

- [ ] **Step 1:** Follow `deploy/README.md`.
- [ ] **Step 2:** With nothing running locally: label an issue → link in the job summary → log in → Approve → result on the issue.
- [ ] **Step 3:** Check the public job log for keys and connection strings; rotate anything found.
- [ ] **Step 4:** Wait 30 minutes and open the page again (cold database).
- [ ] **Step 5:** Record the flow (under 2 minutes) and link it in `README.md`. Commit: `Add the demo video`.

**Done when:** the spec's two checks pass. Vercel Hobby is for non-commercial use.

# Phase 2: Find the Culprit. Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Name the commit that broke it, or say "not sure".

**Architecture:** One `evaluate(sha)` function (check out, rebuild the environment as of that date, run the test several times) drives a good-point search, `git bisect` and a three-way confirm. No model is called in this phase, so a weak model does exactly as well as a strong one here. It also catches bad tests from Phase 1: a test that asserts the wrong thing usually has no release where it passes.

**Tech Stack:** Phase 1 stack, `git bisect`, `uv pip compile --exclude-newer`.

**Spec:** `Kulp-build-plan.pdf`, Phase 2.

## Global Constraints

- "Try the version the reporter says worked, else walk back release tags."
- "Packages capped at the commit's date, cached by resolved package set."
- "Each test runs several times, and mixed results count as skip."
- Confirm: "fails at the culprit, passes at its parent, passes on HEAD after reverting the culprit."
- "No confident wrong answers." Every doubtful path ends in `not_sure` with a reason.
- No LLM calls in this phase. `worked_in` comes from Phase 1.
- Every task updates the docs in its own commit (overview, "Documentation"). This phase writes `docs/how-it-works/2-find-culprit.md`, and is not done until that page is complete.

## Review Focus

1. The bug already exists in the oldest tag tried: `not_sure`, not the oldest commit (Task 3).
2. The good tag is on a release branch, so it is not an ancestor of HEAD (Task 4).
3. At old commits the test fails for another reason (the feature did not exist yet): skip, not bad (Task 2).
4. The reverted-HEAD commit is dated today: it must be built with HEAD's date (Task 5).
5. The test is already flaky on HEAD: stop before bisecting (Task 6).

---

### Task 1: Git history helpers

**Files:** Create `src/kulp/services/gitrepo.py`; Test `tests/services/test_gitrepo.py` (real temp repos via `make_repo`)

**Interfaces (Produces):**
- `commit_date(repo_dir: str, sha: str) -> str` (committer date, RFC 3339 UTC)
- `release_tags(repo_dir: str, head: str) -> list[str]` newest first, final releases only (`v?N(.N)*`)
- `resolve_version(repo_dir: str, version: str) -> str | None`
- `merge_base(repo_dir: str, a: str, b: str) -> str`
- `revert_on(repo_dir: str, head: str, culprit: str) -> str | None` (sha of a temporary revert commit; `None` on conflict)
- `subject(repo_dir, sha) -> str`, `diff(repo_dir, sha) -> str`

- [ ] **Step 1: Failing tests**

```python
def test_release_tags_newest_first_skips_prereleases(tagged_repo):   # v1.0, v1.1, v2.0rc1
    assert release_tags(tagged_repo.path, "HEAD") == ["v1.1", "v1.0"]

@pytest.mark.parametrize("asked", ["1.1", "v1.1", "1.1.0"])
def test_resolve_version(tagged_repo, asked):
    assert resolve_version(tagged_repo.path, asked) == tagged_repo.sha("v1.1")

def test_resolve_unknown_version(tagged_repo):
    assert resolve_version(tagged_repo.path, "9.9; rm -rf /") is None

def test_revert_conflict_returns_none(conflicting_repo):
    assert revert_on(conflicting_repo.path, "HEAD", conflicting_repo.culprit) is None

def test_revert_merge_commit_uses_first_parent(merge_repo):
    assert revert_on(merge_repo.path, "HEAD", merge_repo.merge_sha)
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `subprocess` calls to git with list arguments. `revert_on` works in a temporary `git worktree`, commits with `-c user.name=kulp -c user.email=kulp@localhost`, adds `-m 1` for merges, and points `refs/heads/kulp-revert` at the result so sandbox clones can fetch it.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Add git history helpers`.

### Task 2: Dated environment rebuild and verdict

**Files:** Modify `src/kulp/sandbox/docker.py`, `server.py`, `client.py`; Create `src/kulp/analysis/bisect.py`; Test `tests/sandbox/test_docker.py`, `tests/analysis/test_bisect.py`

**Interfaces (Produces):**
- `install(workspace_id, workdir, cap_date: str | None = None) -> InstallResult` (also on the MCP tool and `Sandbox.install`)
- `pick_python(requires_python: str | None, commit_date: str) -> str`
- `env_key(python: str, pins: str) -> str`
- `Verdict = Literal["good","bad","skip"]`
- `classify(runs: list[RunResult], exception_type: str | None) -> Verdict`
- `make_evaluator(deps: Deps, state: RunState) -> Callable[..., Verdict]` called as `evaluate(sha, cap_date=None)`; `None` means that commit's date

- [ ] **Step 1: Failing tests**

```python
def test_pick_python_respects_date():          # newest CPython released 180+ days before the commit
    assert pick_python(None, "2022-01-15T00:00:00Z") == "3.9"

def test_pick_python_respects_requires_python():
    assert pick_python(">=3.11", "2022-01-15T00:00:00Z") == "3.11"

def test_env_key_ignores_order_and_comments():
    assert env_key("3.9", "a==1\nb==2\n") == env_key("3.9", "# via x\nb==2\na==1\n")
    assert env_key("3.9", "a==1") != env_key("3.10", "a==1")

def test_cached_env_image_skips_dependency_install(fake_run_with_existing_image, tmp_path): ...
    # asserts InstallResult.ok and that no "uv pip install -r" command ran

FAIL = RunResult(outcome="failed", exception_type="ValueError")
OK = RunResult(outcome="passed")

@pytest.mark.parametrize("runs,want", [
    ([OK, OK, OK], "good"), ([FAIL, FAIL, FAIL], "bad"), ([OK, FAIL, OK], "skip"),
    ([RunResult(outcome="failed", exception_type="AttributeError")] * 3, "skip"),
    ([RunResult(outcome="error")] * 3, "skip"), ([RunResult(outcome="timeout")] * 3, "skip"),
    ([], "skip")])
def test_classify(runs, want):
    assert classify(runs, "ValueError") == want

def test_evaluate_skips_when_install_fails(deps_install_fails, state):
    assert make_evaluator(deps_install_fails, state)("abc") == "skip"
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement the rebuild in this order, all inside containers:
  1. Python version table: 3.8 2019-10-14, 3.9 2020-10-05, 3.10 2021-10-04, 3.11 2022-10-24, 3.12 2023-10-02, 3.13 2024-10-07, 3.14 2025-10-07. uv downloads it with `uv venv /env --python X.Y`.
  2. `uv pip compile <pyproject.toml|setup.py|setup.cfg> <test requirements> --exclude-newer <cap_date>` with the declared test extras, plus `pytest`.
  3. Image `kulp-env:<key[:16]>` missing: install the pins and commit it.
  4. From that image copy the source, `uv pip install -e /src --no-deps --exclude-newer <cap_date>`, commit `kulp-ws:<id>`.
  `make_evaluator` stops repeating as soon as results are mixed. It checks out from `state.repo_dir` (so the temporary revert commit is reachable); `checkout` clones a local path directly, without the mirror cache.
  `classify` compares exception type only. `# shortcut: type only, compare normalised messages if Phase 2 evals show false "bad"`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5 (manual):** install a commit that is 3+ years old. Check in the log that build dependencies (e.g. `setuptools`) are also dated before the cap. If they are not, pass a build constraint file.
- [ ] **Step 6:** Commit: `Rebuild environments as of the commit date`.

### Task 3: Good-point search

**Files:** Create `src/kulp/analysis/good_point.py`; Test `tests/analysis/test_good_point.py`

**Interfaces (Produces):** `find_good(repo_dir: str, head: str, worked_in: str | None, evaluate, max_tags: int = 10) -> str | None`

- [ ] **Step 1: Failing tests** (fake `evaluate` from a `{sha: verdict}` map)

```python
def test_reported_version_tried_first(tagged_repo): ...        # returns it; evaluate called once
def test_falls_back_to_tags_when_reported_version_is_bad(tagged_repo): ...
def test_skip_tag_does_not_stop_the_walk(tagged_repo): ...
def test_all_bad_returns_none(tagged_repo): ...
def test_no_tags_returns_none(untagged_repo): ...
def test_stops_at_max_tags(many_tags_repo):
    evaluate = Counting("bad")
    assert find_good(many_tags_repo.path, "HEAD", None, evaluate, max_tags=3) is None
    assert evaluate.calls == 3
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Return the first tag that evaluates `good`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Search for a good release`.

### Task 4: Bisect loop

**Files:** Modify `src/kulp/analysis/bisect.py`; Test `tests/analysis/test_bisect.py`

**Interfaces (Produces):**
- `class BisectResult(BaseModel): culprit: str | None; reason: str = ""; steps: list[tuple[str, Verdict]] = []`
- `bisect(repo_dir: str, good: str, bad: str, evaluate, max_steps: int = 40) -> BisectResult`

- [ ] **Step 1: Failing tests** (real repo of 10 commits, commit 6 breaks a file; `evaluate` reads that file at the sha)

```python
def test_finds_breaking_commit(broken_repo):
    assert bisect(broken_repo.path, broken_repo.shas[0], broken_repo.shas[-1], broken_repo.evaluate).culprit == broken_repo.shas[5]

def test_skip_next_to_culprit_gives_none(broken_repo):   # commit 5 evaluates "skip"
    r = run_bisect(skip={4})
    assert r.culprit is None and "skipped" in r.reason

def test_good_not_ancestor_uses_merge_base(branched_repo): ...   # finds the right commit
def test_merge_base_already_bad_gives_none(branched_repo_bad_base): ...
def test_repo_is_reset_afterwards(broken_repo): ...              # HEAD unchanged, even if evaluate raises
def test_max_steps_gives_none(broken_repo): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** If `good` is not an ancestor of `bad`, evaluate their merge base and use it only if `good`. Then `git bisect start <bad> <good>`, loop `evaluate(HEAD)` → `git bisect good|bad|skip`, read "is the first bad commit" or "only 'skip'ped commits left", and `git bisect reset` in `finally`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Bisect with good, bad and skip`.

### Task 5: Confirm step

**Files:** Create `src/kulp/analysis/confirm.py`; Test `tests/analysis/test_confirm.py`

**Interfaces (Produces):** `confirm(repo_dir: str, head: str, culprit: str, evaluate) -> tuple[bool, str]`

- [ ] **Step 1: Failing tests**

```python
def test_confirmed_when_all_three_hold(broken_repo): ...       # (True, "")
@pytest.mark.parametrize("broken_check", ["culprit", "parent", "reverted_head"])
def test_any_check_failing_is_not_confirmed(broken_check): ...  # reason names the check
def test_revert_conflict_is_not_confirmed(conflicting_repo):
    ok, reason = confirm(...)
    assert not ok and "revert conflicts" in reason

def test_reverted_head_uses_head_date(broken_repo, recording_evaluate):
    confirm(broken_repo.path, "HEAD", broken_repo.culprit, recording_evaluate)
    assert recording_evaluate.cap_dates[-1] == commit_date(broken_repo.path, "HEAD")
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** culprit must be `bad`, first parent `good`, reverted HEAD `good`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Confirm the culprit`.

### Task 6: Wire into the graph

**Files:** Create `src/kulp/nodes/culprit.py`; Modify `src/kulp/models.py`, `graph.py`, `cli.py`; Test `tests/test_graph.py`, `tests/test_cli.py`

**Interfaces (Produces):**
- `class Culprit(BaseModel): sha: str; subject: str; diff: str`
- `RunState` gains `good_sha: str = ""`, `culprit: Culprit | None = None`
- Node `find_culprit(state, deps) -> dict` setting `status` to `culprit_found` or `not_sure`

- [ ] **Step 1: Failing tests**

```python
def test_not_reproduced_never_bisects(deps_not_reproducing): ...
def test_flaky_on_head_is_not_sure(deps_flaky):
    s = run(URL, deps_flaky)
    assert s.status == "not_sure" and "flaky" in s.reason and s.good_sha == ""
def test_full_path_finds_culprit(deps_regression): ...
def test_next_candidate_is_tried_when_first_has_no_good_point(deps_bad_then_good_candidate):
    s = run(URL, deps_bad_then_good_candidate)
    assert s.status == "culprit_found" and s.test == s.candidates[1]
def test_no_model_calls_while_finding_culprit(deps_regression): ...
def test_cli_prints_culprit_or_not_sure(capsys): ...   # "Culprit: <sha12> <subject>" / "Not sure: <reason>"
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `find_culprit` goes through `state.candidates` in order. For each: require `evaluate(head_sha) == "bad"` under the dated environment (this also catches flakiness), then good point → bisect → confirm. The first confirmed culprit wins and its test becomes `state.test`. If none is confirmed, `not_sure` with the first candidate's reason. `# shortcut: no cross-check between candidates, add one if Phase 5 shows wrong culprits from bad tests`. Conditional edge after `reproduce`. CLI exit 0 for culprit found, 2 for `not_sure`.
- [ ] **Step 4:** `uv run pytest -q` → PASS.
- [ ] **Step 5:** Commit: `Find the culprit after reproducing`.

### Task 7: Acceptance run (spends LLM credits, ask first)

**Files:** Create `evals/phase2.json` (`[{"issue": url, "ref": sha, "culprit": sha}]`), `evals/run_phase2.py`

- [ ] **Step 1:** Collect 5–8 regressions whose breaking commit you have checked by hand, at least one needing an old environment.
- [ ] **Step 2:** The script runs each and prints `right | wrong | not sure` with counts. Run it with the weak model and with the strong one.
- [ ] **Step 3:** For every `wrong`, find the cause, add a unit test, fix, rerun.

**Done when:** zero wrong answers, and old commits install and run.

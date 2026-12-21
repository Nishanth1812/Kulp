# Phase 5: Prove It Works. Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Real numbers for the resume, including how close a weak model gets to a strong one.

**Architecture:** A `bench/` package builds a checked dataset, runs Kulp and two baselines on the same issues, and computes the table from JSONL results. It reuses Kulp's evaluator, bisect and confirm.

**Tech Stack:** Kulp itself, the SWT-bench harness, Langfuse API.

**Spec:** `Kulp-build-plan.pdf`, Phase 5.

## Global Constraints

- Each KulpBench entry: a merged regression fix, "with the breaking commit confirmed by running the fix's test".
- Baselines "on the same issues: plain git bisect with Kulp's test but no environment rebuild, and LLM-only ranking of commit diffs".
- README shows "reproduction rate, culprit accuracy, wrong-culprit rate, build recovery rate and cost per issue".
- Every number in the README comes from a results file in `bench/results/`. No estimates.
- Every step that calls the LLM needs your approval and a spend cap.
- Every system runs with both models on the same cases. Target: the weak model within 10 points of the strong one on reproduction rate and culprit accuracy, with a wrong-culprit rate no higher.
- A reproduction counts only if the test fails at `head_sha` and passes at `fix_sha`. Kulp's own claim is not enough.
- KulpBench is never used for tuning; `evals/` is.
- Every task updates the docs in its own commit (overview, "Documentation"). This phase writes `docs/how-it-works/5-benchmark.md`, and is not done until that page is complete.

## Review Focus

1. Issue comments written after the fix give away the answer (Task 1).
2. An outage (Docker, LLM, rate limit) is counted as "not sure": it must be retried, not scored (Task 3).
3. A run stopped halfway restarts and pays twice (Task 3).
4. One model's run stops at the cost cap: the gap is computed only over cases both models finished (Task 4).
5. An entry whose ground truth depends on the same code being measured (Task 1: hand check).

---

### Task 1: Build KulpBench

**Files:** Create `bench/__init__.py`, `bench/dataset.py`, `bench/kulpbench.jsonl`; Test `tests/bench/test_dataset.py`

**Interfaces (Produces):**

```python
class Entry(BaseModel):
    id: str; issue_url: str; head_sha: str          # the fix's parent
    culprit_sha: str; fix_sha: str; test: ReproTest # the fix's test, never shown to any system
    as_of: str                                      # when the fix PR was opened
    verified_by_hand: bool = False
def leaks_answer(issue_text: str, entry: Entry) -> bool
def build_entry(candidate: dict, evaluate_factory) -> Entry | str   # str = rejection reason
def load(path: Path) -> list[Entry]                 # verified entries only
```

- [ ] **Step 1: Failing tests**

```python
def test_leak_detected_for_culprit_sha_and_fix_pr(): ...
def test_entry_rejected_if_fix_test_passes_before_fix(): ...
def test_entry_rejected_if_culprit_unconfirmed(): ...
def test_load_skips_unverified(tmp_path): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Candidates: merged PRs in popular pytest repos, linked to an issue, labelled or described as a regression, that add a test. The fix's test must fail at `head_sha` and pass at `fix_sha`; then `find_good` → `bisect` → `confirm`. `as_of` goes to `fetch_issue`, so later comments are hidden.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Collect 30–50 entries. Read each culprit diff yourself before setting `verified_by_hand`. Also hand-label a few regressions where the automatic search failed, so the set is not only what Kulp can build.
- [ ] **Step 6:** Commit: `Add KulpBench`.

### Task 2: Baselines

**Files:** Create `bench/baselines.py`; Test `tests/bench/test_baselines.py`

**Interfaces (Produces):** `plain_bisect(entry, test: ReproTest, good: str, deps) -> str | None`; `llm_rank(entry, report: BugReport, good: str, deps) -> str | None`; `bare(entry, report: BugReport, deps) -> ReproTest | None` (one model call for a test: no extraction, gates or retries)

- [ ] **Step 1: Failing tests**

```python
def test_plain_bisect_never_passes_a_cap_date(deps): ...   # install called with cap_date=None
def test_plain_bisect_uses_kulps_test_not_the_fix_test(deps): ...
def test_llm_rank_rejects_sha_outside_range(deps): ...
def test_llm_rank_batches_large_ranges(deps_500_commits): ...  # no prompt over the size limit
def test_bare_makes_exactly_one_model_call(deps): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `plain_bisect` is `bisect()` with an evaluator using the Phase 1 install (no date cap). `llm_rank`: shortlist 10 from subjects and diffstat in batches, then rank their truncated diffs; may answer "not sure". `bare` shows what the same model does without Kulp around it. `plain_bisect` and `llm_rank` get the same `good` point Kulp found; record when there was none.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Add baselines`.

### Task 3: Benchmark runner and SWT-bench

**Files:** Create `bench/run.py`, `bench/swt.py`; Test `tests/bench/test_run.py`, `tests/bench/test_swt.py`

**Interfaces (Produces):**

```python
class Result(BaseModel):
    id: str; system: Literal["kulp","plain_bisect","llm_rank","bare"]; model: str; run_id: str
    fail_to_pass: bool = False           # fails at head_sha, passes at fix_sha
    reproduced: bool; culprit_sha: str | None; reason: str; infra_error: bool = False
    commits: list[tuple[str, bool, bool]] = []   # sha, plain install ok, dated install ok
    cost_usd: float | None = None
def run_all(entries, system, out: Path, max_cost_usd: float, run_one) -> None
# swt.py
def predictions(rows: list[dict], run_one) -> list[dict]   # {instance_id, model_name_or_path, model_patch}
PYTEST_REPOS: frozenset[str]
```

- [ ] **Step 1: Failing tests**

```python
def test_resume_skips_finished_ids(tmp_path): ...
def test_infra_error_is_retried_next_time(tmp_path): ...
def test_stops_at_cost_cap(tmp_path): ...
def test_claimed_reproduction_that_still_fails_after_the_fix_is_not_counted(): ...
def test_swt_excludes_non_pytest_repos():
    assert "django/django" not in PYTEST_REPOS and "sympy/sympy" not in PYTEST_REPOS
def test_prediction_patch_adds_one_test_file(): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** `run_all` appends one JSON line per case and model; a finished case is one with the same id, system and model. `Result.model` is `<provider>:<model>` from the env file, so running twice needs no new option. A provider rate limit or daily quota counts as an infra error and is retried on the next run. `commits` comes from also trying a plain install (no tests) on every commit Kulp evaluated. SWT rows: instances of `princeton-nlp/SWE-bench_Lite`; score with the harness at `logic-star-ai/swt-bench` (`python -m src.main --dataset_name princeton-nlp/SWE-bench_Lite --predictions_path … --filter_swt --run_id …`). Check the prediction format against its README first. The harness needs Linux (WSL or Actions).
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit: `Add benchmark runner`.

### Task 4: Metrics, run and report

**Files:** Create `bench/report.py`; Modify `README.md`; Test `tests/bench/test_report.py`

**Interfaces (Produces):** `metrics(results: list[Result], entries: list[Entry]) -> dict[tuple[str, str], dict[str, float | None]]` (keyed by system and model); `gap(results, weak: str, strong: str) -> dict[str, float | None]` (weak minus strong, shared cases only); `failure_cause(result, entry) -> str`

| Metric | Definition (infra errors excluded) |
|---|---|
| Reproduction rate | fail-to-pass / cases |
| False reproduction rate | claimed reproduced but not fail-to-pass / cases |
| Culprit accuracy | correct culprit / cases |
| Wrong-culprit rate | named a wrong commit / cases |
| Build recovery rate | plain failed and dated succeeded / plain failed |
| Cost per issue | mean Langfuse cost over cases |

Failure causes: `not_reproduced`, `no_good_point`, `install_failed`, `flaky`, `revert_conflict`, `wrong_culprit`.

- [ ] **Step 1: Failing tests**

```python
def test_metrics_on_fixed_sample(): ...        # exact values for 4 hand-written results
def test_empty_denominator_is_none(): ...
def test_infra_errors_are_excluded(): ...
def test_not_sure_is_not_counted_as_wrong(): ...
def test_gap_uses_only_cases_both_models_finished(): ...
```

- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Costs come from Langfuse by `session_id = run_id`; set the model's price in Langfuse first and poll, since ingestion lags.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5 (ask first):** run 3 cases, project the total cost, agree a cap, then run KulpBench for all four systems and the SWT-bench subset, each with the weak and the strong model. Keep models and settings fixed. Free-tier quotas may not cover a whole run: restart it later and it continues. Pin a specific model, not an auto-routing alias, so every case uses the same one.
- [ ] **Step 6:** README: results table by system and model with case counts, the weak-to-strong gap against the target (met or missed), cost per issue, failure analysis by cause, and limits (pytest subset of SWT-bench; the model may have seen these public repos in training; dataset size; with 30 to 50 cases, 10 points is only 3 to 5 cases).
- [ ] **Step 7:** Fill in the resume lines with these numbers only. Commit: `Publish benchmark results`.

## Optional extras (only after the above)

In order of value: an SZZ-style baseline given the real fix; smarter bisect through merge commits; pre-building the next candidates while one is testing. Each gets its own short plan.

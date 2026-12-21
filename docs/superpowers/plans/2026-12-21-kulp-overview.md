# Kulp: plan index

Spec: [`Kulp-build-plan.pdf`](../../../Kulp-build-plan.pdf)

| Order | Plan | Ends with |
|---|---|---|
| 1 | [Reproduce the bug](2026-12-21-phase-1-reproduce.md) | `kulp run <issue-url>` writes a failing test or says it can't |
| 2 | [Find the culprit](2026-12-21-phase-2-find-culprit.md) | A breaking commit, or "not sure" |
| 3 | [Fix, approve, post](2026-12-21-phase-3-approve-post.md) | Nothing reaches GitHub without a click |
| 4 | [Deploy for free](2026-12-21-phase-4-deploy.md) | Label an issue, approve from a web page |
| 5 | [Prove it works](2026-12-21-phase-5-prove.md) | Measured numbers in the README |

Start a phase only when the previous phase's "Done when" checks pass. Re-read the later plan first and fix anything the earlier phase changed.

## Design goal: a weak model performs like a strong one

Kulp's quality must come from the program around the model, not from the model. Every phase follows these rules:

1. **Code first.** Anything git, pytest, `ast` or a regular expression can answer is never asked of a model. Commit hashes, file paths, line numbers and imports come from code.
2. **Small questions.** One narrow job per call, within `KULP_CONTEXT_CHARS` (default 12,000 characters).
3. **Simple answers.** A code block, `YES`/`NO`, or `KEY: value` lines. No JSON mode, no tool calling, no copying text exactly.
4. **Execution decides.** Sample several candidates and keep the ones that pass checks. A model opinion is used only where no check exists, and then it must be unanimous.
5. **Grounded facts.** A value the model reads from the issue is kept only if it appears in the issue text.
6. **Fail safe.** When the model is too weak, the answer is "could not reproduce" or "not sure", never a guess.

**Measured, not assumed.** Phase 5 runs the same cases with the weak model and with a strong reference model. Target: reproduction rate and culprit accuracy within 10 points of the strong model, and a wrong-culprit rate no higher. Reproduction is the step most likely to miss it, because writing a test still needs understanding. Culprit finding uses no model at all.

**Assumed weak model (please confirm):** about an 8k-token context, unreliable JSON, no tool calling, served by Groq, OpenRouter or Gemini.

## Decisions made beyond the spec (please confirm)

1. **LLM providers:** Groq, OpenRouter and Gemini, chosen with `KULP_PROVIDER` and `KULP_MODEL`. Each has its own key variable (`GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`). Groq and OpenRouter accept OpenAI-style requests and share one client. Gemini uses Google's own `google-genai` library and its Interactions API, with request storage turned off and no temperature. Weak and strong models differ only in these variables; develop against the weak one. Local models are not supported (one more table row would add them).
2. **Sandbox:** drives the `docker` CLI. No Docker SDK, no bind mounts (`docker cp` + `docker commit`), so Windows and Linux behave the same.
3. **GitHub:** reads use the REST API through `urllib`; writes go through the official GitHub MCP server, pinned to a release.
4. **Web page:** password login and CSRF token. The spec names neither, but without them anyone with the URL could approve.
5. **Approval link:** printed in the Actions job summary, never posted on the issue before approval.
6. **Edit button:** edits the comment text only. The fix diff is read-only, because a hand-edited fix has not been tested.
7. **Bisect:** uses `git bisect` itself. A revert that conflicts gives "not sure".
8. **SWT-bench Lite:** only repos that use pytest (Django and SymPy are excluded), reported with that subset size.
9. **The revert is a fix of last resort:** if no model-written fix passes, Kulp offers a tested revert of the culprit, labelled as one.
10. **Two models in Phase 5:** the spec lists a second model as an optional extra. The design goal makes it required.

## Dependencies to approve

- Base (also what Vercel installs): `flask`, `psycopg[binary]`, `pydantic`
- Extra `agent`: `langgraph`, `langgraph-checkpoint-postgres`, `psycopg[pool]`, `mcp>=2,<3`, `openai`, `google-genai>=3,<4`, `langfuse>=5,<6`
- Dev: `pytest`
- Build: `uv_build` (needed for the `kulp` command and the `src/` layout)

## What you supply

| Needed by | Item |
|---|---|
| Phase 1 | Keys for the providers you want to use (Groq, OpenRouter, Gemini), a weak and a strong model name, Langfuse keys, Docker running, one small pytest repo with known issues |
| Phase 2 | A handful of regressions whose breaking commit you know |
| Phase 3 | A Postgres you start yourself, a test repo, a fine-grained GitHub token for it |
| Phase 4 | Public demo repo, Neon, Langfuse Cloud, Vercel account |
| Phase 5 | Approval to spend LLM credits, and a spend cap |

## Layout

```
src/kulp/
  cli.py  config.py  models.py  deps.py  graph.py
  nodes/       one file per graph step: intake, reproduce, culprit, fix, approve, post
  analysis/    the logic: extract, context, gates, good_point, bisect, confirm, patch
  services/    the outside world: llm, github, github_mcp, gitrepo, store
  sandbox/     docker, server, client
  web/         app, dispatch, templates/
tests/         mirrors src/kulp/ and bench/; shared fakes in tests/fixtures/
bench/         benchmark (Phase 5)
evals/         acceptance sets
deploy/        workflows and setup notes
docs/          documentation and plans
.github/       CI
app.py         three-line entry point for Vercel (Phase 4)
```

Where code goes: `nodes/` reads and writes run state and calls the other packages. `analysis/` never imports `nodes/`. Only `services/` and `sandbox/` talk to anything outside the process. Every `__init__.py` stays empty, so the web app can import `services.store` without loading the agent packages.

## Documentation

Written as we build, so you can return later and understand the whole project.

| File | Answers | Updated |
|---|---|---|
| `docs/README.md` | Where to start, reading order, glossary | When a page or term is added |
| `docs/architecture.md` | How the whole system fits: flow diagram, run state, folders, what is trusted | When the structure changes |
| `docs/how-it-works/<phase>.md` | One page per phase: each part, why it exists, a worked example, how to run it, what goes wrong | Every task |
| `docs/decisions.md` | Each choice, what else was considered, why, and where we left the plan | When a choice is made |

Rules:
- Docs change in the same commit as the code they describe.
- Explain why and how the parts connect. Link to files and functions; do not copy code.
- Write for someone who has forgotten everything. Define a term the first time.
- Problems we hit and how we solved them go on the phase page.
- Each phase page ends with five questions, with answers, to test your understanding.
- Diagrams are Mermaid, so GitHub renders them.
- Never describe something as working before it has run.

## Rules for every phase

- Python 3.12+, pytest only. Tests use no network, LLM, database or Docker daemon; those are manual checks listed in the tasks.
- Tests go in `tests/`, mirroring `src/kulp/` (shared fakes and repo builders in `tests/fixtures/`), named `test_<name>.py`, each covering success, failure and edge cases.
- Commit locally on `dev` for every meaningful change; plain sentences, no prefixes, no mention of tools.
- Push `dev` only when a task is complete, and merge to `main` only when a phase is complete. Ask for explicit approval before each push or merge (`docs/workflow.md`).
- CI (`.github/workflows/ci.yml`) runs the tests on every push to `dev`; a failing run is fixed before the next task.
- Issue text, repo code and model output are untrusted. They run only inside sandbox containers, which get no secrets.
- New environment variables are added to `.env.example`. Run locally with `uv run --env-file .env ...`.

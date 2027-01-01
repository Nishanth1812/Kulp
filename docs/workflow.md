# How we work

## Branches

| Branch | Holds | Changes when |
|---|---|---|
| `main` | Finished phases | A phase passes its "Done when" checks and the merge is approved |
| `dev` | Finished phases, pushed for CI before merging | A phase is complete and the push is approved |

## The cycle

1. Commit locally on `dev` after every meaningful change.
2. When a task is complete, its tests must pass on this machine; the commit stays local.
3. When a phase is complete, ask to push `dev`. CI runs on the push, and a failing run is fixed first.
4. Then ask to merge `dev` into `main`.

**Nothing is pushed to `dev` or merged into `main` without the owner's explicit approval.** Approval covers that one push or merge, not later ones.

Commit messages are plain sentences with no prefixes.

## CI

[ci.yml](../.github/workflows/ci.yml) runs on every push to `dev` and `main`, on version tags and on pull requests. It installs the exact versions in `uv.lock` and runs the tests.

- It fails if `uv.lock` does not match `pyproject.toml`. Fix that with `uv lock`, and commit the result.
- It needs no secrets. Tests never call a model, GitHub, a database or Docker.
- It can only read the repository.
- The actions are pinned to commit hashes, so a moved tag cannot change what runs.

[live.yml](../.github/workflows/live.yml) is the second workflow. It runs the issue reader against real GitHub issues (see [Phase 1](how-it-works/1-reproduce.md#checking-it-against-real-issues)).

- It runs on a push to `dev` or a pull request only when the reader, `scripts/` or the workflow itself changes, because it depends on GitHub being up and takes a few minutes.
- It uses the job's own read-only token. No secret needs to be added.
- A failure can mean a bug, or that GitHub or a listed issue changed. The log names the address and what differs.

Run the same checks before asking to push:

```
uv sync --extra agent --locked
uv run pytest -q
```

## Tests

All tests live in `tests/`, never beside the code. Their folders mirror `src/kulp/`, so `src/kulp/services/llm.py` is tested in `tests/services/test_llm.py`.

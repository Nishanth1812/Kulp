# How we work

## Branches

| Branch | Holds | Changes when |
|---|---|---|
| `main` | Finished phases | A phase passes its "Done when" checks and the merge is approved |
| `dev` | Finished tasks | A task is complete and the push is approved |

## The cycle

1. Commit locally on `dev` after every meaningful change.
2. When a task is complete and its tests pass, ask to push `dev`.
3. CI runs the tests on the push. A failing run is fixed before the next task.
4. When a phase is complete, ask to merge `dev` into `main`.

**Nothing is pushed to `dev` or merged into `main` without the owner's explicit approval.** Approval covers that one push or merge, not later ones.

Commit messages are plain sentences with no prefixes.

## CI

[ci.yml](../.github/workflows/ci.yml) runs on every push to `dev`. It installs the exact versions in `uv.lock` and runs the tests.

- It fails if `uv.lock` does not match `pyproject.toml`. Fix that with `uv lock`, and commit the result.
- It needs no secrets. Tests never call a model, GitHub, a database or Docker.
- It can only read the repository.
- The actions are pinned to commit hashes, so a moved tag cannot change what runs.

Run the same checks before asking to push:

```
uv sync --extra agent --locked
uv run pytest -q
```

## Tests

All tests live in `tests/`, never beside the code. Their folders mirror `src/kulp/`, so `src/kulp/services/llm.py` is tested in `tests/services/test_llm.py`.

# Contributing

How work is branched, checked and merged is in [docs/workflow.md](docs/workflow.md).

```
uv sync --extra agent --locked
uv run pytest -q
```

- Tests live in `tests/`, mirroring `src/`, and use no network, model or database.
- Every fix or new behaviour comes with a test.
- Some sandbox tests are skipped on Windows and run on Linux.

# Kulp documentation

Kulp takes a GitHub issue, writes a test that fails for the reported reason, finds the commit that broke it, proposes a fix, and posts to GitHub only after a maintainer approves.

**Built:** all five phases. `kulp run <issue-url>` turns an issue into a failing test ([how](how-it-works/1-reproduce.md)) and looks for the commit that broke it ([how](how-it-works/2-find-culprit.md)). It then [writes a fix, waits for your approval and posts](how-it-works/3-fix-approve-post.md); this has been run end to end on a small test repository, [hosted for free](how-it-works/4-deploy.md). The [benchmark results](how-it-works/5-benchmark.md) are provisional.

## Read in this order

1. [Architecture](architecture.md): the whole system on one page.
2. [Phase 1: Reproduce the bug](how-it-works/1-reproduce.md): how each part works.
3. [Phase 2: Find the culprit](how-it-works/2-find-culprit.md): how the breaking commit is found.
4. [Phase 3: Fix, approve, post](how-it-works/3-fix-approve-post.md): how a fix is written and checked, and how a run waits.
5. [Phase 4: Deploy for free](how-it-works/4-deploy.md): where each piece runs online.
6. [Phase 5: Prove it works](how-it-works/5-benchmark.md): the benchmark, how its cases are checked and the first results (provisional).
7. [Decisions](decisions.md): why it is built this way.
8. [How we work](workflow.md): branches, commits, CI and tests.
9. [Plans](superpowers/plans/2026-12-21-kulp-overview.md): the task-by-task build plans.

## Glossary

| Term | Meaning |
|---|---|
| Run | One attempt to handle one issue, from start to result |
| Run state | The record a run carries from step to step (`RunState`) |
| Node | One step of the graph, such as reading the issue |
| Graph | The order in which nodes run (built with LangGraph) |
| Reproduction | A test that fails because of the reported bug |
| Culprit | The commit that introduced the bug |
| Sandbox | A Docker container where the target project's code runs, cut off from your machine |
| Provider | The company serving the model: Groq, OpenRouter or Gemini |
| Weak model | A small, cheap model. Kulp is designed to work well with one |

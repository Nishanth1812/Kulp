# Phase 2: Find the culprit

**Goal:** name the commit that broke it, or say "not sure".

**Built so far:** the questions about git history (Task 1 of 7). Nothing uses them yet.

## The idea

The test from Phase 1 is a yes/no detector: it fails today. If it passes on an old release, a commit in between changed that, and a binary search (`git bisect`) finds it. No model is called in this phase; test results make every decision.

## Git history

[services/gitrepo.py](../../src/kulp/services/gitrepo.py) asks `git` about the checkout that Phase 1 made.

| Function | Answers | Used for |
|---|---|---|
| `release_tags` | which releases existed at this commit, newest first | finding one where the test passes |
| `resolve_version` | which commit is "version 1.1" | trying what the reporter says worked, first |
| `merge_base` | where two branches split | a good release that is on another branch |
| `revert_on` | this code with one commit undone | confirming the suspect |
| `commit_date` | when a commit was made | installing packages as of that day |
| `subject`, `diff` | what the commit says and changes | showing the answer |

**Terms.** A *tag* is a name pinned to one commit, usually a release. A *revert* is a new commit that undoes an earlier one. A *merge commit* has two parents; undoing it means saying which side to keep, and Kulp keeps the first, the branch that was merged into.

Choices worth knowing:

- Only final releases count: `1.2`, `v1.2.3`. A release candidate or a tag like `latest` is left out.
- Releases are ordered by their numbers, so `1.10` is newer than `1.9`.
- Releases made after the commit under test are left out. Without that, a run on an old commit could pick a "good" release that already contains the fix.
- A version the reporter names is looked up among real tags. Anything else, including text that is not a version, gives no answer.
- `revert_on` works in a temporary second checkout (a git *worktree*), so the main one never changes. The result is kept on a branch named `kulp-revert`, so a later copy of the repository still has it.

**The repository is a stranger's, and this code runs on your machine, not in Docker.** Git can run scripts called *hooks* at points such as checkout and commit. Some machines are set up to take hooks from a folder inside the project, which would let the project run code on your computer. Every call here switches hooks off.

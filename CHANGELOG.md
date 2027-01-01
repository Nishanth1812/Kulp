# Changelog

## Unreleased

Not in any tag yet, so the deploy workflows (pinned to 0.4.1) do not run it.

- Security: review page sign-in and sign-out hardened; only the approved text is posted; LFS filters off; sandbox and GitHub images pinned by digest.
- The review page password must now be 20 characters or more.
- Finding the culprit: planted failures are rejected in more places, more releases are searched, and HEAD is installed as of its own date.
- Sandbox: Python 3.14, one time budget per test, proxy settings passed on.
- Review page: waiting runs are listed, and there is a health check.
- `db-setup` must be run again.

## 0.4.1 - 2026-12-29

- Pull requests open ready for review, not as drafts.
- The review page is laid out as the steps Kulp took.
- `db-setup` uses the database's direct address when there is one.
- The hosted page runs beside the database, deploys only from `main`, and sends the bare address to sign-in.

## 0.4.0 - 2026-12-29

- First tagged version: reproduce an issue, find the commit, propose a fix, review it, post after approval, and the workflows and guide to deploy it.

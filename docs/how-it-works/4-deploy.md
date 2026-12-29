# Phase 4: Deploy for free

**Goal:** run Kulp with no server of your own.

**Built:** task 1 of 4: [the signal from the page](#approving-from-the-hosted-page) and [the password limit](#guessing-the-password). The workflows, the hosting setup and the real check are still to come, so nothing is deployed yet.

## The shape of it

A run waits hours for a person, and no free service keeps a program waiting that long. So the run stops, is saved, and a second job carries it on.

| Piece | Runs on | Job |
|---|---|---|
| Tests, finding the commit, the fix | GitHub Actions | has Docker, starts only when asked |
| Saved runs | Neon (Postgres) | remembers everything between jobs |
| Review page | Vercel | where a maintainer signs in and approves |

## Approving from the hosted page

On your own machine, `kulp serve` posts from a background thread. A hosted page cannot: it may be stopped as soon as it has answered, and it has neither Docker nor the agent's packages. So it asks GitHub to start a workflow (`repository_dispatch`).

[`from_env`](../../src/kulp/web/app.py) builds that page from environment variables and refuses to start if one is missing.

- **Only the run id is sent.** The workflow reads the decision from the database, so a signal sent by someone else posts nothing.
- **If GitHub cannot be told**, the run goes back to waiting and the page says why, so Approve can be clicked again. A rejection stands, because it needs nothing posted.
- **Only our own error messages are shown.** An error from a library can quote the request's headers, and the token is in them.

## Guessing the password

The page will be public, so one address gets 10 tries in 15 minutes. After that even the right password is refused, without being looked at. Signing in clears the count.

- **The count is in the database** (`kulp_sign_ins`), because a hosted page keeps nothing in memory between requests. Run `kulp db-setup` again to create the table.
- **It is one statement**, so guesses sent all at once are each counted.
- **It is per address**, so a stranger cannot lock the maintainer out. The address is the one the host's proxy reports; `from_env` trusts exactly one proxy, and [Vercel overwrites that header](https://vercel.com/docs/headers/request-headers) so a visitor cannot make one up.
- **What it does not stop:** someone with very many addresses. Keep the password long and random.

## Test yourself

1. Someone learns a run id and sends the signal themselves. What happens?
2. Why is the attempt counted before the password is checked, and in the same statement?
3. Why does a failed signal reopen an approval but not a rejection?

<details><summary>Answers</summary>

1. The workflow finds no approval in the database and posts nothing.
2. Otherwise many requests at once could all pass the check before any of them was counted.
3. A rejection has nothing to post, and undoing a person's "no" is never right.

</details>

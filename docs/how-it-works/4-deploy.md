# Phase 4: Deploy for free

**Goal:** run Kulp with no server of your own.

**Built and live:** [the signal from the page](#approving-from-the-hosted-page), [the password limit](#guessing-the-password), [the two workflows](#the-two-workflows) and [the hosting setup](#hosting-the-page). On the test repository, adding the label runs the job, and approving on the hosted page opens the pull request. A demo recording is still to come, and Reject has not been tried on the hosted page.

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
- **It is per address**, so a stranger elsewhere cannot lock the maintainer out. Someone behind the same public address (an office or a shared network) can. The address is the one the host's proxy reports; `from_env` trusts exactly one proxy, and [Vercel overwrites that header](https://vercel.com/docs/headers/request-headers) so a visitor cannot make one up.
- **What it does not stop:** someone with very many addresses. Keep the password long and random.

## The two workflows

They are kept in [deploy/workflows](../../deploy/workflows) and copied into the repository whose issues Kulp handles. Both check out Kulp at a fixed commit (`91fd055e76e61f6fd1f19b1b182e97ddc4732640`, tagged `v0.4.1`), so a later change to Kulp does not silently run with your secrets.

| | [kulp-run.yml](../../deploy/workflows/kulp-run.yml) | [kulp-resume.yml](../../deploy/workflows/kulp-resume.yml) |
|---|---|---|
| Starts when | the `kulp` label is added to an issue | the page sends `kulp-resume` |
| Does | `kulp run`, saves the run, shows the review link | `kulp resume`, posts what was approved |
| Can write to GitHub | no | yes |
| Has model keys | yes | no |
| Time limit | 90 minutes | 15 minutes |

- **The job that reads strangers' text cannot write.** It uses the read-only token GitHub makes for each job. Only the resume job gets `KULP_GITHUB_TOKEN`.
- **Nothing from outside is written into a script.** The issue's address and the run id arrive as environment variables. `kulp resume` also refuses anything that is not a run id.
- **One job per issue at a time**, set on the job. Set on the whole workflow, adding any other label would push a waiting run out of the queue.

**What the public can see.** On a public repository, anyone can read a job's log and summary. So in a job, `kulp run` shows only the link: the explanation and the fix stay private until you approve them. The progress lines still name the commits being tested.

**Who can start a run.** Adding a label needs triage rights on the repository. An issue template that adds `kulp` by itself would let anyone start one, so do not make one.

**If a job fails.** When `kulp resume` itself fails, the run goes back to waiting and the page says why. If the job failed before Kulp ran (the checkout or the install), or was cancelled, the run still says approved: use "Re-run failed jobs" on the Actions tab. A run that hits the 90 minutes leaves nothing to review.

## Hosting the page

[deploy/README.md](../../deploy/README.md) gives the steps. Two files at the top of the repository are for Vercel:

- [app.py](../../app.py) is where Vercel looks for a Flask `app`. It adds `src/` to the import path, so the page works whether or not Kulp itself gets installed.
- [vercel.json](../../vercel.json) says this is a Flask app, runs it in Singapore beside the database, deploys `main` only (no previews), and leaves tests and docs out of the function.
- [.vercelignore](../../.vercelignore) matters only if you deploy from your own folder with the `vercel` command: it keeps `.env` from being uploaded, which Vercel would otherwise do.

**The page needs almost nothing:** Flask, psycopg and pydantic, which are the project's plain dependencies. Everything the agent needs is in the `agent` extra, which Vercel does not install. The page was started from a clean environment holding only the plain set.

## Checked on a real database

Against Postgres 17: `db-setup` twice, 20 sign-in attempts sent at once (counted 1 to 20), the count starting again after 15 minutes, the hosted sign-in refusing the eleventh try, and a failed `kulp resume` putting its run back to waiting.

It also found one bug. A `DATABASE_URL` pasted with a new line at its end, which a settings box keeps, made `kulp resume` try the address until it gave up. `kulp` now trims the values it reads.

## Test yourself

1. Someone learns a run id and sends the signal themselves. What happens?
2. Why is the attempt counted before the password is checked, and in the same statement?
3. Why does a failed signal reopen an approval but not a rejection?
4. Why does the run job not get the token that can write?

<details><summary>Answers</summary>

1. The workflow finds no approval in the database and posts nothing.
2. Otherwise many requests at once could all pass the check before any of them was counted.
3. A rejection has nothing to post, and undoing a person's "no" is never right.
4. It reads issues and runs code written by a model from a stranger's text. It never needs to write, so it should not be able to.

</details>

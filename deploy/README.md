# Deploying Kulp

Everything here uses free plans. Do the steps in order. "Target repository" means the one whose issues Kulp handles.

**Before you start:** merge Kulp into `main`, then tag it, because both workflows run that tag:

```
git tag v0.4.1 main
git push origin v0.4.1
```

## 1. Database (Neon)

1. Create a project at [neon.com](https://neon.com). Note its region.
2. In **Connect**, turn **Connection pooling** on and copy the string. Its host name contains `-pooler`.
3. Put it in your local `.env` as `DATABASE_URL`. Turn pooling off, copy that string too and put it in as `DATABASE_URL_UNPOOLED`: schema changes go over the direct address. Or let `neon env pull` write both. Then create the tables:

```
uv run --extra agent --env-file .env kulp db-setup
```

## 2. Traces (Langfuse, optional)

Create a project at [Langfuse Cloud](https://cloud.langfuse.com) and copy its public key, secret key and address. Without the keys, nothing is traced.

## 3. Two tokens

Make both [fine-grained tokens](https://github.com/settings/personal-access-tokens) with access to the target repository only.

| Token | Repository permissions | Where it goes |
|---|---|---|
| posting | Contents, Issues, Pull requests: read and write | the target repository's secrets |
| signal | Contents: read and write | Vercel |

The signal token can push to the target repository, so give it nothing else and no other repository.

## 4. Review page (Vercel)

1. Import the Kulp repository at [vercel.com](https://vercel.com/new), with `main` as the production branch.
2. [vercel.json](../vercel.json) runs the page in Singapore (`sin1`). If your database is elsewhere, change `regions` to the [region](https://vercel.com/docs/regions) nearest it.
3. Add these as secrets, for **Production only**, so that preview deployments of other branches never hold them:

| Name | Value |
|---|---|
| `DATABASE_URL` | the pooled string |
| `KULP_WEB_PASSWORD` | 20 or more random characters |
| `KULP_SECRET_KEY` | `python -c "import secrets; print(secrets.token_hex(32))"` |
| `KULP_DISPATCH_REPO` | `owner/name` of the target repository |
| `KULP_DISPATCH_TOKEN` | the signal token |

4. Deploy and note the address. `<address>/login` should show the sign-in page. Only `main` is deployed: [vercel.json](../vercel.json) turns preview deployments off.

Vercel's free plan is for non-commercial use.

## 5. Target repository

1. Copy both files from [workflows](workflows) into `.github/workflows/` on its **default branch**.
2. Add these under **Settings, Secrets and variables, Actions**.

| Secret | Value |
|---|---|
| `DATABASE_URL` | the pooled string |
| `KULP_GITHUB_TOKEN` | the posting token |
| `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY` | only the one your provider needs |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | optional |

| Variable | Value |
|---|---|
| `KULP_REPO` | `owner/name` of your Kulp repository |
| `KULP_PROVIDER` | `groq`, `openrouter` or `gemini` |
| `KULP_MODEL` | the model's name; a free one costs nothing |
| `KULP_WEB_URL` | the Vercel address |
| `LANGFUSE_BASE_URL` | optional |
| `KULP_CONTEXT_CHARS`, `KULP_ATTEMPTS`, `KULP_MODEL_TIMEOUT_S` | optional |

3. Create a label named `kulp`. Do not let an issue template add it, or anyone could start a run.

## 6. Check it

Add the `kulp` label to an issue. The job's summary links to the review page. Sign in, approve, and the result appears on the issue. Then read both job logs and check that no key or database address is in them.

## Backup and rollback

**Database:** Neon can restore to an earlier point in time, within a window that depends on your plan. For anything older, export with `pg_dump` against `DATABASE_URL_UNPOOLED`. To restore, create a new Neon branch or project from a backup and point `DATABASE_URL` at it, then run `kulp db-setup` only if the schema is missing.

**Review page:** Vercel keeps past deployments. Roll back by promoting an older production deployment, or redeploy an earlier commit on `main`.

**Workflows:** The copied workflows pin a Kulp commit hash. To roll back Kulp itself, change `ref:` in both workflow files to an older full SHA (with the tag in the comment), commit on the target repository's default branch, and leave `KULP_REPO` unchanged unless you move the Kulp repository too.

## Limits to know

- **Money:** `kulp run` has no spending cap. With a paid model, set one at the provider.
- **Time:** the run job stops after 90 minutes. A project with a long history or slow tests can reach that, and then there is nothing to review.
- **No reuse between jobs:** hosted runners start empty, so the installed environments (`kulp-env`) are rebuilt each time.
- **Old runs are kept.** Delete finished rows from `kulp_runs`, and their checkpoints, when you no longer want them. Their diffs and logs are stored there.
- **A stuck query:** connections time out after 10 seconds, but a query has no limit of its own. A pooled connection refuses that setting at connect time, so set it on the database role instead: `ALTER ROLE <role> SET statement_timeout = '30s'`.

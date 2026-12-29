# Deploying Kulp

Everything here uses free plans. Do the steps in order. "Target repository" means the one whose issues Kulp handles.

**Before you start:** merge Kulp into `main`, then tag it, because both workflows run that tag:

```
git tag v0.4.0 main
git push origin v0.4.0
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
| `KULP_CONTEXT_CHARS`, `KULP_ATTEMPTS` | optional |

3. Create a label named `kulp`. Do not let an issue template add it, or anyone could start a run.

## 6. Check it

Add the `kulp` label to an issue. The job's summary links to the review page. Sign in, approve, and the result appears on the issue. Then read both job logs and check that no key or database address is in them.

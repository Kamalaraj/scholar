# Deploying Scholar (Phase 9)

Production layout:

```
Browser ──► Cloudflare (optional challenge) ──► Vercel: Next.js frontend   scholar.example.com
   │
   └──────► Render: FastAPI backend (Docker, always on)                      api.scholar.example.com
                 └──► Neon: Postgres 17 + pgvector
```

Replace `scholar.example.com` with your domain everywhere below. A domain you own is required: Clerk production instances and Cloudflare both need one.

Do the steps in order. Each one gives values the next one needs.

## 1. Neon (database)

The project is already linked (`.neon`, branch `production`).

1. In the Neon console, open the project and pick Postgres 17 on the `production` branch.
2. **Connect → Pooled connection**: copy the URL (its host contains `-pooler`). This is `DATABASE_URL`.
   - The app turns `postgresql://` into `postgresql+psycopg://` itself.
   - Alembic strips `-pooler` itself, so migrations use the direct connection (`Settings.migration_database_url`).
3. pgvector: the first migration runs `CREATE EXTENSION IF NOT EXISTS vector`. Nothing to do by hand.
4. Backups: check **Settings → Point-in-time restore** is on (the default history window is enough). Test one restore into a new branch once (audit 3.13).
5. Use the role Neon creates for the database (`neondb_owner`). It is not a Postgres superuser (audit 3.5).

## 2. Clerk (production instance)

1. Clerk dashboard → your app → **Create production instance**, domain `scholar.example.com`.
2. Add the DNS records Clerk lists (`clerk.`, `accounts.`, email CNAMEs) at your DNS host. If you use Cloudflare (step 6), set them to **DNS only**.
3. Note these values:

| Value | Where it goes |
| --- | --- |
| Publishable key `pk_live_...` | Vercel `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` |
| Secret key `sk_live_...` | Vercel `CLERK_SECRET_KEY` |
| `https://clerk.scholar.example.com` | Render `CLERK_ISSUER`, Vercel `CLERK_CSP_HOSTS` |
| `https://clerk.scholar.example.com/.well-known/jwks.json` | Render `CLERK_JWKS_URL` |
| `https://scholar.example.com` | Render `CLERK_AUTHORIZED_PARTIES` and `FRONTEND_ORIGIN` |

## 3. Render (backend)

1. Render dashboard → **New → Blueprint** → connect `Kamalaraj/scholar`. Render reads `render.yaml` at the repo root and creates `scholar-api`:
   - Docker image from `docker/backend.Dockerfile`, non-root user.
   - `free` plan: sleeps after 15 minutes with no traffic and wakes in about a minute. Runs time out at 10 minutes, so they finish before the service can sleep.
   - Migrations: the free plan has no pre-deploy step, so run `make migrate` (with `DATABASE_URL` pointing at Neon) **before** pushing a schema change. On the paid `starter` plan, add `preDeployCommand: alembic upgrade head` to `render.yaml` instead.
   - `/api/v1/health` as the health check (checks the database too).
   - `FORWARDED_ALLOW_IPS` set so the per-IP rate limit sees the real client address (audit A-018).
2. Fill in the `sync: false` variables: `DATABASE_URL` (step 1), `GROQ_API_KEY`, `TAVILY_API_KEY`, the three `CLERK_*` values and `FRONTEND_ORIGIN` (step 2), and `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` for tracing.
3. **Settings → Custom domains**: add `api.scholar.example.com` and create the CNAME Render shows. Render issues the certificate and serves HTTPS only.
4. Check: `curl https://api.scholar.example.com/api/v1/health` returns `{"status":"ok","db":"ok"}`.

## 4. Vercel (frontend)

1. **Add New → Project** → import `Kamalaraj/scholar`, **Root Directory `frontend`**. Vercel detects Next.js.
2. Environment variables (Production):

| Name | Value |
| --- | --- |
| `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY` | `pk_live_...` |
| `CLERK_SECRET_KEY` | `sk_live_...` |
| `NEXT_PUBLIC_API_URL` | `https://api.scholar.example.com/api/v1` |
| `CLERK_CSP_HOSTS` | `https://clerk.scholar.example.com` |

   `NEXT_PUBLIC_API_URL` and `CLERK_CSP_HOSTS` are read at build time (CSP header), so redeploy after changing them.
3. **Settings → Domains**: add `scholar.example.com`.
4. HSTS and the other security headers come from `frontend/next.config.ts` in production builds.

## 5. Check the whole stack

1. Open `https://scholar.example.com`, sign up, run a quick brief, approve the plan, read the report (TP-9.1). The browser console should be empty.
2. CORS: `curl -sI -H "Origin: https://evil.example" https://api.scholar.example.com/api/v1/health` has no `access-control-allow-origin` header (TP-9.2).
3. Langfuse shows a trace for the run, tagged `production`.
4. Render logs show the client's public IP on requests, not a `10.x` address.

## 6. Cloudflare challenge (optional)

Shows Cloudflare's "Verifying you are human" page before the site loads. It works only on your own domain.

1. Add the domain to Cloudflare (free plan) and switch your registrar's nameservers to the two Cloudflare gives you. Cloudflare imports the existing DNS records; check them against this table:

| Record | Target | Proxy status |
| --- | --- | --- |
| `scholar.example.com` | Vercel's value (`cname.vercel-dns.com` or the A record Vercel shows) | **Proxied** (orange) |
| `api.scholar.example.com` | Render's value | **DNS only** (grey) |
| Clerk records (`clerk.`, `accounts.`, email) | Clerk's values | **DNS only** (grey) |

   The API must stay DNS only: `fetch` calls and the SSE stream cannot solve a challenge, so they would get a 403 page and runs would break. Clerk requires DNS only for its records.
2. **SSL/TLS → Overview → Full (strict)**. Other modes cause redirect loops with Vercel.
3. **Security → WAF → Custom rules → Create rule**, action **Managed Challenge**, expression:

   ```
   (http.host eq "scholar.example.com" and not starts_with(http.request.uri.path, "/.well-known/acme-challenge/"))
   ```

   The exception lets Vercel renew its certificate.
4. **Security → Settings → Challenge Passage**: 1 day, so a visitor passes once a day.
5. For automated checks (Playwright TP-9.x, Lighthouse), add a rule **above** the challenge: action **Skip** (all remaining custom rules) when `any(http.request.headers["x-scholar-check"][*] eq "<long random value>")`. Send that header from the test runner only, and keep the value out of git.
6. Leave "Under Attack mode" off; it is an emergency switch, not a setting to keep on.

No code change is needed: the challenge page is served by Cloudflare before the app loads, and the app's CSP already allows `challenges.cloudflare.com` for Clerk's own bot check.

Trade-off: Vercel does not recommend another proxy in front of it (its CDN and analytics then see Cloudflare instead of visitors). The alternative without a proxy is a **Challenge** rule in Vercel's Firewall.

## 7. Phase 9 gate

- Playwright MCP against the production URL: TP-9.1 to TP-9.3.
- Re-run audit sections 3.1, 3.9 and 3.13 against production, and re-measure Lighthouse Best Practices on the Clerk production instance (audit A-010).

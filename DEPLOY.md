# Deploying to Vercel

One Vercel project, two services (root `vercel.json`): `frontend` (Vite static build) and `backend` (FastAPI as one
Python function, entry `backend/index.py`). `/api/*` goes to the backend, everything else to the SPA.

## 1. Database (Neon free tier, or Supabase)
1. Create a Neon project, then copy the **Pooled connection** string (host contains `-pooler`). On Supabase, use the
   **Transaction pooler** URL on port 6543. `postgres://` is accepted, and `sslmode=require` is added automatically.
2. Create the tables once from your PC (safe to run again):
   `cd backend && set DATABASE_URL=<pooled url> && .venv\Scripts\python -m app.init_db`
   Alternatively, set `ADMIN_SECRET`, deploy, then send `curl -X POST https://<app>/api/admin/init-db -H "X-Admin-Secret: <secret>"`.

## 2. Import into Vercel
Push to GitHub, open Vercel and choose **Add New → Project**, then import the repo with **Root Directory = repository root**
(services come from `vercel.json`). Python 3.12 comes from `backend/.python-version`. Function `maxDuration` is 300 s
(the Hobby maximum). On Pro, raise it in `vercel.json` (up to 800) and `SUPERVISOR_RUN_DEADLINE_SECONDS` with it.

## 3. Environment variables (Production and Preview)
| Name | Purpose |
|---|---|
| `ENVIRONMENT` | `production` (strict checks, Secure cookies, no /docs) |
| `DATABASE_URL` | pooled Postgres URL (use a separate Neon branch for Preview) |
| `JWT_SECRET_KEY` | random value of 32+ characters (`python -c "import secrets;print(secrets.token_urlsafe(48))"`). The app refuses to start without it |
| `FRONTEND_ORIGINS` | `https://<project>.vercel.app,https://<custom domain>` (CORS allow-list) |
| `GOOGLE_CLIENT_ID` | OAuth Web client ID (empty disables Google sign-in) |
| `ADMIN_SECRET` | optional: enables `/api/admin/init-db` (remove it after setup) |
| `RESEARCH_DAILY_LIMIT`, `REGENERATE_DAILY_LIMIT` | per-user daily caps (defaults 25 / 50) |
| `SUPERVISOR_RUN_DEADLINE_SECONDS` | default 270, keep below maxDuration |
| `VITE_API_URL` | leave empty (same origin). Set it only if the API is hosted elsewhere |
Every other option is listed in `backend/.env.example` and `frontend/.env.example`.

## 4. Google Cloud Console (APIs & Services → Credentials → your OAuth Web client)
- **Authorized JavaScript origins:** `https://<project>.vercel.app`, your custom domain, and `http://localhost:5173` for dev.
  Preview URLs change per deploy, so add a fixed preview alias (for example the branch URL `https://<project>-git-<branch>-<team>.vercel.app`)
  or test Google sign-in on Production only.
- **Authorized redirect URIs:** none needed. The app uses the Google Identity Services popup (ID token).

## 5. First deploy and smoke test
Deploy, then check:
1. `GET /api/health` returns `{"status":"ok","database":"ok"}`.
2. Register and log in (the cookie is `Secure; HttpOnly; SameSite=Lax`).
3. Search for AAPL and run research. The workflow panel streams live, the run ends completed or partial, and a failed agent can be retried.
4. Check the Risk tab and the Report tab, download the PDF and Markdown, and open the print view.
5. Log out, then confirm that any action returns you to sign-in.

## Rollback and logs
- **Rollback:** Vercel → Deployments → pick the last good one → **Promote to Production** (or `vercel rollback`).
- **Logs:** Vercel → Project → **Logs** (filter by `/api/research`), or `vercel logs <deployment-url>`.

## Known limits and fallback plan
- **Time limit:** a research run executes inside `POST /api/research/{id}/run` and must finish within maxDuration.
  The global deadline (270 s) stops agents early and saves a **partial** result. A run cut off anyway is marked partial
  after 6 minutes without progress, and its saved results stay usable.
- **Cold starts:** the first request after idle loads pandas and yfinance, which takes a few seconds. LangGraph and reportlab load only when needed.
- **Yahoo Finance:** shared Vercel IPs can be rate-limited. Calls have a 20 s timeout and 1 retry, and responses are cached in
  the DB (2 min to 24 h). If Yahoo fails, the user sees an error and no data is invented.
- **Fallback:** if runs keep hitting the limit, move only `backend/` to a long-running host (Render, Railway or Fly:
  `uvicorn app.main:app --host 0.0.0.0 --port $PORT`). Keep the frontend on Vercel, set `VITE_API_URL` to the backend URL,
  add the Vercel origin to `FRONTEND_ORIGINS`, and set `COOKIE_SAMESITE=none`.

# AGENTS.md

IdeaBRD: a personal idea board (tiles with notes, to-dos, progress, live GitHub data) whose source of truth is moving from Postgres to git: each idea is an `IDEA.md` file. Web app (FastAPI + SvelteKit) plus an Android app that reads the board straight from git.

This repo's own status, goals and open to-do list live in [IDEA.md](IDEA.md), and the tile for this project is built from it. This repo also *defines* the IDEA.md format: the parser/renderer is `backend/app/ideafile.py` (the `GUIDANCE` constant is the HTML-comment rule block written into every file), with a byte-for-byte Kotlin port in `android/core`. When you edit IDEA.md, keep the YAML frontmatter (`status`, `progress`, optional `site`/`site_public`) and the `## Todos` checkbox list intact, keep each to-do on one line, keep `(#12)` issue references when rewording, and tick or add to-dos there when your change completes or creates one. The first paragraph of the notes can be shown on the public page, so keep internals out of it.

## Stack

- Backend: Python 3.12, FastAPI, async SQLAlchemy + asyncpg, Alembic, Authlib (Google OIDC, GitHub OAuth), httpx.
- Frontend: SvelteKit (Svelte 5, `adapter-static`) + Tailwind, served by nginx; Vitest.
- Android: Capacitor 6 shell + Kotlin (`android/core` is plain JVM Kotlin, `android/app` has JGit/Keystore plugins). JDK 17, SDK `platforms;android-35`.
- Infra: Helm chart, CloudNativePG, External Secrets Operator + OpenBao, Traefik ingress, Argo CD. Images on Docker Hub (`ncging/ideabrd-{backend,frontend}`).

## Layout

- `backend/app/`: FastAPI app. `routers/` (auth, board, collaborators, ideas, public, repos, todos, webhooks), `ideafile.py` (IDEA.md parse/render), `ideamerge.py` (semantic merge), `gitsync.py`, `publisher.py`/`dualwrite.py`/`reconcile.py` (board repo), `store.py` (git-backed store), `rank.py` (fractional ranks), `sessions.py` (in-memory sessions), `config.py` (env settings).
- `backend/alembic/versions/`: migrations `0001`..`0013`.
- `backend/tests/`: pytest suite (GitHub mocked with `respx`); `tests/live/` hits the real GitHub API; `regenerate_golden.py`.
- `frontend/src/`: SPA (`routes/`, `lib/components/`, `lib/native/` for the Capacitor bridge).
- `android/`: `core/` (Kotlin port of `ideafile`/`rank`/`boardrepo`/`ideamerge` + tests), `app/` (Capacitor shell, `BoardPlugin`, `AuthPlugin`), `scripts/`.
- `fixtures/idea-files/`: golden IDEA.md files both renderers are asserted against.
- `chart/`: Helm chart (both Deployments, Ingress, Traefik middleware, ESO/SecretStore, CNPG cluster, pg_dump backup CronJob).
- `docs/github-projects-v2.md`: decision record (Projects v2 rejected).
- `docker-compose.yml`, `.env.example`: local stack.

## Setup

```bash
cp .env.example .env    # works as-is: no Google/GitHub creds = built-in dev login
```

Settings are env vars read by `backend/app/config.py` (see `.env.example` for names: `DATABASE_URL`, `SESSION_SECRET`, `GOOGLE_*`, `GITHUB_*`, `GITHUB_WEBHOOK_SECRET`, `BOARD_DUAL_WRITE`, `COOKIE_SECURE`, `FRONTEND_URL`).

## Run locally

```bash
docker compose up --build   # db :5432, backend :8000 (/api/health, /docs), frontend :5173 (Vite proxies /api)
```

The compose backend runs `alembic upgrade head` then uvicorn with `--reload`, with `backend/app` and `backend/alembic` bind-mounted. Without compose:

```bash
cd backend && python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
uvicorn app.main:app --reload             # needs Postgres at DATABASE_URL
cd frontend && npm install && npm run dev
```

## Test

```bash
cd backend && pytest -q                       # CI: backend-build.yaml, before the image build
cd backend && pytest tests/live -m live -v    # real GitHub; skipped unless IDEABRD_GITHUB_TOKEN set (weekly in CI)
cd frontend && npm test                       # vitest; CI: frontend-build.yaml, before the image build
cd frontend && npm run check                  # svelte-check types
cd android && ./gradlew :core:test            # Kotlin port vs fixtures; works without an Android SDK
```

## Build

- Images: `docker build backend` / `docker build frontend` (the frontend Dockerfile runs `npm run build`). The backend image installs from `backend/requirements.txt`, which mirrors `pyproject.toml` dependencies; update both when adding a runtime dep.
- Android debug APK: `cd frontend && npm ci && npm run build && npx cap copy android && cd ../android && ./gradlew :app:assembleDebug`.

## Deploy

- Push to `main` under `backend/**` or `frontend/**` triggers `.github/workflows/{backend,frontend}-build.yaml`: test, build and push `ncging/ideabrd-*:YYYY-MM-DD.HH.MM` (+ `latest`), then `sed`-bump the image tag in `chart/values.yaml` and commit it back to `main`. Argo CD rolls it out from `chart/`.
- The Argo CD Application is not in this repo (the README points at `argocd/ideabrd-application.yaml`, which doesn't exist here); it lives in the app-of-apps config elsewhere.
- Secrets come from OpenBao via ESO (`kv/ideabrd/db`, `kv/ideabrd/backend`, `kv/ideabrd/github`; paths set in `chart/values.yaml`).
- Migrations run as a `migrate` initContainer (`alembic upgrade head`) on every backend rollout (`migrations.enabled`).
- Android release: push a `v*` tag; `android-release.yaml` builds, signs (repo secrets `ANDROID_KEYSTORE_*`, `ANDROID_KEY_*`) and attaches APK + AAB to a GitHub Release.
- Verify: `kubectl -n ideabrd get externalsecrets,cluster,pods,job,ingress` and `curl https://<fqdn>/api/health`.

## Conventions

- Don't hand-edit image tags in `chart/values.yaml`; CI owns them. Expect CI bump commits on `main` and rebase over them.
- Schema changes need a new numbered Alembic revision in `backend/alembic/versions/`.
- IDEA.md format changes: update `ideafile.py` and the Kotlin `IdeaFile.kt` together, then `cd backend && python -m tests.regenerate_golden`. Both suites are meant to fail until both renderers match.
- No linter or formatter is configured in the repo.

## Gotchas

- Parsing is lenient and silently drops what it can't read: the heading must be `## Todos`/`## To-Dos`, only `- [ ]`/`- [x]` single-line items survive, a later `## ` ends the list. Plain to-dos match by exact text, so rewording one resets its checkbox.
- Postgres is still authoritative; every mutation is dual-written to the board repo (`BOARD_DUAL_WRITE`). The publisher refuses to overwrite commits it didn't make.
- WebSocket live sync and in-memory sessions assume a single backend replica; a restart signs everyone out.
- `respx` mocks agree with whatever the code believes about GitHub; the live suite exists because a mocked-green publisher couldn't make a first commit to an empty repo.
- GitHub webhook endpoint is disabled when `GITHUB_WEBHOOK_SECRET` is empty. `backend.githubOAuth`/`webhooks: true` without the OpenBao values breaks the whole ExternalSecret sync.
- CNPG runs one instance; nightly `pg_dump` to a PVC is the backup.
- Android: AGP drops `_`-prefixed asset dirs (SvelteKit's `_app`); a build-time check guards this. `cap copy` output is gitignored.

## Other docs

- [README.md](README.md): architecture, deploy/values reference, sign-in, data model, git sync and file format rules, board repo, backups, tests.
- [android/README.md](android/README.md): building and signing the app, sign-in flows.
- [fixtures/README.md](fixtures/README.md): golden files.
- [docs/github-projects-v2.md](docs/github-projects-v2.md).

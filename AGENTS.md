# AGENTS.md

IdeaBRD: a personal idea board (tiles with notes, to-dos, progress, live GitHub data) kept in git: each idea is an `IDEA.md` file, in the board repo or in the idea's own repo. There is no database. Web app (FastAPI + SvelteKit) plus an Android app that reads the board straight from git.

This repo's own status, goals and open to-do list live in [IDEA.md](IDEA.md), and the tile for this project is built from it. This repo also *defines* the IDEA.md format: the parser/renderer is `backend/app/ideafile.py` (the `GUIDANCE` constant is the HTML-comment rule block written into every file), with a byte-for-byte Kotlin port in `android/core`. When you edit IDEA.md, keep the YAML frontmatter (`status`, `progress`, optional `site`/`site_public`) and the `## Todos` checkbox list intact, keep each to-do on one line, keep `(#12)` issue references when rewording, and tick or add to-dos there when your change completes or creates one. The first paragraph of the notes can be shown on the public page, so keep internals out of it.

## Stack

- Backend: Python 3.12, FastAPI, Authlib (GitHub OAuth), httpx.
- Frontend: SvelteKit (Svelte 5, `adapter-static`) + Tailwind, served by nginx; Vitest.
- Android: Capacitor 6 shell + Kotlin (`android/core` is plain JVM Kotlin, `android/app` has JGit/Keystore plugins). JDK 17, SDK `platforms;android-35`.
- Infra: Helm chart, External Secrets Operator + OpenBao, Traefik ingress, Argo CD. Images on Docker Hub (`ncging/ideabrd-{backend,frontend}`).

## Layout

- `backend/app/`: FastAPI app. `routers/` (auth, board, ideas, public, repos, todos, webhooks) are thin; `ideas.py` is what they call (one view of an idea whether the board holds it or a repo does); `store.py` reads and commits the board repo, `linked.py` the ideas' own repos and issues; `ideafile.py` (IDEA.md parse/render), `ideamerge.py` (merging notes), `rank.py` (fractional ranks), `sessions.py` (in-memory sessions), `github.py` (API client), `config.py` (env settings).
- `backend/tests/`: pytest suite against `fakegithub.py`, an in-memory GitHub that enforces its rules; `tests/live/` hits the real GitHub API; `regenerate_golden.py`.
- `frontend/src/`: SPA (`routes/`, `lib/components/`, `lib/native/` for the Capacitor bridge).
- `android/`: `core/` (Kotlin port of `ideafile`/`rank`/`boardrepo`/`ideamerge` + tests), `app/` (Capacitor shell, `BoardPlugin`, `AuthPlugin`), `scripts/`.
- `fixtures/idea-files/`: golden IDEA.md files both renderers are asserted against.
- `chart/`: Helm chart (both Deployments, Ingress, Traefik middleware, ExternalSecret).
- `docs/github-projects-v2.md`: decision record (Projects v2 rejected).
- `docker-compose.yml`, `.env.example`: local stack.

## Setup

```bash
cp .env.example .env    # then an OAuth app, or DEV_LOGIN=true + GITHUB_TOKEN. Edits are real commits.
```

Settings are env vars read by `backend/app/config.py` (see `.env.example` for names: `SESSION_SECRET`, `BOARD_REPO`, `DEV_LOGIN`, `GITHUB_*`, `GITHUB_WEBHOOK_SECRET`, `COOKIE_SECURE`, `FRONTEND_URL`).

## Run locally

```bash
docker compose up --build   # backend :8000 (/api/health, /docs), frontend :5173 (Vite proxies /api)
```

Without compose:

```bash
cd backend && python -m venv .venv && . .venv/bin/activate && pip install -e ".[dev]"
uvicorn app.main:app --reload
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
- Secrets come from OpenBao via ESO (`kv/ideabrd/backend`, `kv/ideabrd/github`; paths set in `chart/values.yaml`).
- Android release: push a `v*` tag; `android-release.yaml` builds, signs (repo secrets `ANDROID_KEYSTORE_*`, `ANDROID_KEY_*`) and attaches APK + AAB to a GitHub Release.
- Verify: `kubectl -n ideabrd get externalsecrets,pods,ingress` and `curl https://<fqdn>/api/health`.

## Conventions

- Don't hand-edit image tags in `chart/values.yaml`; CI owns them. Expect CI bump commits on `main` and rebase over them.
- IDEA.md format changes: update `ideafile.py` and the Kotlin `IdeaFile.kt` together, then `cd backend && python -m tests.regenerate_golden`. Both suites are meant to fail until both renderers match.
- No linter or formatter is configured in the repo.

## Gotchas

- Parsing is lenient and silently drops what it can't read: the heading must be `## Todos`/`## To-Dos`, only `- [ ]`/`- [x]` single-line items survive, a later `## ` ends the list. Plain to-dos match by exact text, so rewording one resets its checkbox.
- An edit is a function applied to the current file and re-applied when GitHub answers 409, never a file rendered from what a page showed. Keep new writes that way.
- GitHub's reads can trail its writes by seconds. `store.supersede`/`is_superseded` ignore a version we just replaced; don't cache around them.
- Idea ids are `store.id_for(slug)`, shared with the browser and the phone. To-do ids are hashes too, and stay under 2^53.
- WebSocket live sync and in-memory sessions assume a single backend replica; a restart signs everyone out.
- The live suite exists because a mocked-green publisher couldn't make a first commit to an empty repo. When GitHub surprises you, teach `fakegithub.py` the rule.
- GitHub webhook endpoint is disabled when `GITHUB_WEBHOOK_SECRET` is empty. `backend.githubOAuth`/`webhooks: true` without the OpenBao values breaks the whole ExternalSecret sync.
- Android: AGP drops `_`-prefixed asset dirs (SvelteKit's `_app`); a build-time check guards this. `cap copy` output is gitignored.

## Other docs

- [README.md](README.md): architecture, deploy/values reference, sign-in, git sync and file format rules, board repo, tests.
- [android/README.md](android/README.md): building and signing the app, sign-in flows.
- [fixtures/README.md](fixtures/README.md): golden files.
- [docs/github-projects-v2.md](docs/github-projects-v2.md).

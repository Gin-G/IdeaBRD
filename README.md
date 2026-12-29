# IdeaBRD

A personal **idea board**. Log in with GitHub, get a grid of tiles — one per idea — and click
into any tile for notes, a to-do list, progress tracking, and live GitHub data for repo-linked
ideas. The board **is a git repo** you own: there is no database, every edit is a commit, and
anything committed there shows up on the board. Built to run on Kubernetes.

```
┌──────────── Browser ────────────┐
│  SvelteKit SPA (static, nginx)  │  ← frontend image
└───────────────┬─────────────────┘
       Ingress  │  /api → backend, / → SPA
┌───────────────┴─────────────────┐
│  FastAPI (uvicorn)  /api/*       │  ← backend image
│   ├── GitHub OAuth (Authlib)     │
│   └── GitHub REST (httpx, cached)│
└──────────────────────────────────┘
```

- **Frontend** — SvelteKit compiled to a static SPA (`adapter-static`), served by nginx — and
  packaged as an **Android app** (`android/`), where the same pages read the board from a git
  checkout instead of the API.
- **Backend** — FastAPI. A git client: it reads and writes ideas through the GitHub API with the
  signed-in user's token, and keeps only sessions and caches, in memory.
- **Packaging** — a single Helm chart (`chart/`) with both apps, ingress and secrets.

## Repository layout

| Path        | What                                                            |
|-------------|----------------------------------------------------------------|
| `backend/`  | FastAPI app and tests                                          |
| `frontend/` | SvelteKit SPA (Tailwind), nginx Dockerfile                     |
| `chart/`    | Helm chart (Deployments, Services, Ingress, Secret)            |
| `android/`  | The Android app: Capacitor shell, JGit plugin, shared Kotlin core |
| `fixtures/` | Golden `IDEA.md` files both renderers are held to               |
| `docs/`     | Decisions worth writing down                                    |
| `docker-compose.yml` | Local dev stack                                        |

---

## Public page

Tick **Show on my public page** on any idea you own and it is listed at
`/p/<your GitHub login>`, a page anyone can open without signing in. The flag
is written into the board repo as `public: true` on that tile's `IDEA.md`, and
the page is read from the board repo with your GitHub token while you are signed
in, so a private board works. While you aren't, the server's own `GITHUB_TOKEN`
is used, and only for the board named in `BOARD_REPO`.

What visitors see is deliberately narrow: title, status, progress, to-do
*counts*, the **first paragraph** of the notes, the idea's site only when it is
marked `site_public: true`, and a link to the repo only when the repo is
public. The rest of the notes, the to-do text and private repo names never
leave, and nothing guesses a link out of the notes.

An idea's site is set in the edit form, or in its `IDEA.md`:

```markdown
---
status: active
progress: 70
site: myapp.example.com      # https:// is assumed
site_public: true            # omit for a site behind a login
---
```

`site` is idea-level, so for a linked idea it lives in that repo's own
`IDEA.md`; `public` is board-level and lives on the board repo's tile. The
guidance block written into every `IDEA.md` explains both, so an agent working
in a repo knows its first paragraph may be published.

The same data is JSON at `GET /api/public/<login>`, cached for ten minutes, for
sites that want to render it themselves.

## Local development

```bash
cp .env.example .env        # then set up a way to sign in, below
docker compose up --build
```

- Frontend: http://localhost:5173 (Vite, proxies `/api` → backend)
- Backend:  http://localhost:8000 (`/api/health`, `/docs`)

To sign in, either put a GitHub OAuth app's `GITHUB_CLIENT_ID` / `GITHUB_CLIENT_SECRET` in `.env`
(callback `http://localhost:8000/api/auth/github/callback`), or set `DEV_LOGIN=true` and a
`GITHUB_TOKEN` to be signed in as that token's owner. Either way **edits are real commits**, so
use a board repo you don't mind scribbling on.

### Run the backend directly

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
uvicorn app.main:app --reload
```

### Run the frontend directly

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173
npm run check      # type-check
npm run build      # static SPA -> build/
```

---

## Building images

Images are built by **GitHub Actions** (`.github/workflows/{backend,frontend}-build.yaml`): a
push under `backend/` or `frontend/` builds and pushes a datetime-tagged image
(`ncging/ideabrd-*:YYYY-MM-DD.HH.MM`) to Docker Hub, then `sed`-bumps the tag in
`chart/values.yaml` and commits it back — Argo CD then rolls out the new version. Requires repo
secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`. Trigger the first build manually via
*Actions → Run workflow* (`workflow_dispatch`) to seed real image tags.

To build locally instead:

```bash
docker build -t docker.io/ncging/ideabrd-backend:$(date +%Y-%m-%d.%H.%M) backend
docker build -t docker.io/ncging/ideabrd-frontend:$(date +%Y-%m-%d.%H.%M) frontend
```

---

## Deploying to Kubernetes

The chart (`chart/`) follows the same conventions as the cluster's other apps:
**External Secrets Operator + OpenBao** for all secrets, a single **Traefik** ingress (cert-manager + external-dns) with an
optional security-headers Middleware, and everything driven from `chart/values.yaml`. It is
intended to be deployed by **Argo CD** (see `argocd/ideabrd-application.yaml`).

### Cluster prerequisites

- **External Secrets Operator** (provides `SecretStore` / `ExternalSecret`)
- **Traefik** ingress controller (provides the `Middleware` CRD; `traefik` IngressClass)
- **OpenBao/Vault** reachable at `openbao.openbao.svc.cluster.local:8200`, plus a
  `ClusterSecretStore` named `openbao-k8s-backend` that can read it
- cert-manager `ClusterIssuer` `letsencrypt-cloudflare` and external-dns (for the ingress)

### OpenBao secret paths

The chart's ExternalSecrets read from these KV paths (override via `values.yaml`):

| Path (`kv/...`) | Properties |
|-----------------|------------|
| `ideabrd/backend` | `session_secret`, `webhook_secret` |
| `ideabrd-mcp/server` | `github_token`, shared with IdeaBRD-MCP |
| `ideabrd/github`  | `client_id`, `client_secret` (GitHub OAuth app) |

**GitHub login** needs a GitHub OAuth app (callback
`https://<fqdn>/api/auth/github/callback`) whose `client_id` + `client_secret` live at
`backend.githubSecretPath`, plus `backend.githubOAuth: true` in `values.yaml`. (The flag
gates those two ExternalSecret keys — without the OpenBao values present the sync would fail.)

### Install

Set your hostname, images, and OpenBao paths in `chart/values.yaml`, then either let Argo sync
it, or install directly:

```bash
helm install ideabrd ./chart --namespace ideabrd --create-namespace
```

What happens:

- An `ExternalSecret` (via `openbao-k8s-backend`) materializes the backend config Secret from
  OpenBao.
- One Traefik Ingress on `frontend.fqdn` routes `/api` → backend and `/` → SPA (TLS via
  cert-manager), with a security-headers Middleware attached.

### Key values

| Value | Default | Notes |
|-------|---------|-------|
| `frontend.fqdn` | `ideabrd.nickknows.net` | Public hostname (ingress host + OAuth redirect) |
| `ingress.className` | `traefik` | Ingress class |
| `ingress.securityHeaders` | `true` | Attach the Traefik security-headers Middleware |
| `frontend.container.image` / `backend.container.image` | `docker.io/ncging/ideabrd-*:latest` | Images to deploy |
| `backend.cookieSecure` | `true` | Secure session cookie (HTTPS) |
| `backend.boardRepo` | `Gin-G/ideabrd-board` | The board this server is for |
| `backend.secretPath` / `backend.githubSecretPath` | `ideabrd/backend`, `ideabrd/github` | OpenBao KV paths |
| `backend.githubTokenPath` | `ideabrd-mcp/server` | OpenBao KV path of the read token, shared with IdeaBRD-MCP |

### GitOps with Argo CD

`argocd/ideabrd-application.yaml` is an app-of-apps template mirroring the `rts` Application
(gated by `index .Values "ideabrd" "enable"`, `path: chart/`). Add an `ideabrd` block to your
app-of-apps `values.yaml`:

```yaml
ideabrd:
  enable: true
  source:
    repoURL: https://github.com/Gin-G/IdeaBRD.git
    targetRevision: main
```

---

## Sign-in & sessions

Log in with **GitHub** (OAuth2). The token it grants is what every read and write uses, so the
board shows exactly what that person may see and commits are made as them.

Sessions are held **in the server's memory**; the cookie carries only an opaque id. A restart
signs everyone out, which costs a redirect GitHub normally answers without asking. The browser
also remembers which repo is your board, in a signed cookie, so that survives.

At sign-in the board is, in order: the one this browser last used, `BOARD_REPO` if you own it, or
`<login>/ideabrd-board`. A repo only counts as a board if it carries the `.ideabrd` marker.

**Live sync** goes over a WebSocket (`/api/ws`, authenticated by the session cookie): a change made
in one tab, or arriving by webhook, tells your other tabs to refetch. Sessions, caches and
connections all assume a **single backend replica** (`backend.replicaCount: 1`).

## Working with other people

Collaboration is git's. Give an idea a repo of its own (*Give it a repo* on its page) and add
people to that repo on GitHub; anyone who links it to their own board is reading and editing the
same `IDEA.md`, directly or by branch and pull request.

## Git sync (IDEA.md)

For repo-linked ideas, the idea's details live in an **`IDEA.md`** at the root of the linked
repo — **git is the source of truth**:

```markdown
---
status: active
progress: 60
site: myidea.example.com
---

# My idea

<!-- IdeaBRD parses this file… (format rules, stripped on read) -->

Free-form markdown notes.

## Todos

- [x] set up repo
- [ ] build MVP (#12)
```

- **Reading** — opening a tile (or *Sync now*) fetches `IDEA.md`. The board view reads a repo it
  hasn't seen yet and otherwise uses what it last read. Parsing is lenient, so hand-edits on
  GitHub are fine.
- **Editing** — an edit in the app is applied to the file *as it is now* and committed
  (`… (via IdeaBRD)`), with your token. If someone commits in between, the edit is applied again
  to their version rather than overwriting it.
- **Only what you changed counts.** The edit form sends every field, so a field still holding what
  it showed you is not an edit, and doesn't undo a change made meanwhile. Notes changed on both
  sides are merged (`app/ideamerge.py`); a paragraph both rewrote keeps both versions.
- **Opt-in tracking** — linking a repo that already has an `IDEA.md` adopts it automatically.
  If the repo has none, **nothing is committed there until the user confirms** with "Add IDEA.md
  to repo" (`POST /api/ideas/{id}/sync?init=true`). Until then the board repo holds the idea in
  full, `repo:` key and all.
- A repo that can't be read shows its last known state and the reason (`git_sync_error`). A failed
  edit is reported, never pretended.

### The file format (and how it bites)

Parsing is lenient — it never errors, it just drops what it can't read, which is worse if you
don't know the rules. So **every file IdeaBRD writes carries them**, as an HTML comment plus an
always-present `## Todos` heading: a linked repo is usually edited by someone (or some agent)
who has only the file in front of them, never this README. Comments are stripped on read, so
the block round-trips without showing up on the board.

The block also says what the file is *for*, not just how to write it — that this is the
tracker, that finished work gets ticked off and new work added here rather than in a `TODO.md`
or a plan nobody on the board can see, and that anything worth assigning or writing up at
length should become an issue whose `(#12)` goes on the line. Knowing the syntax and still
keeping your checklist somewhere else leaves the tile just as wrong as a mis-parsed heading.

The parts that silently cost you work:

| Rule | What goes wrong |
|------|-----------------|
| The heading is `## Todos` (or `## To-Dos`), case-insensitive | `## ToDo`, `## TODO`, `## Tasks` don't match — the entire list is parsed as notes instead |
| Only `- [ ]` / `- [x]` lines inside that section survive | `###` sub-headings vanish; a to-do wrapped across two lines is cut at the break |
| A later `## ` heading ends the list | Items after it are notes |
| Prose *outside* the section becomes the tile's notes | Long write-ups are published to the board, not filed away — keep it short |
| Items are identified by their **exact text**, unless they carry `(#12)` | Reword a plain to-do by hand and an app page already open no longer finds it. Issue-backed ones go by number, so they survive rewording |
| `status` ∈ `idea`/`active`/`paused`/`done`, `progress` 0-100 | Anything else in frontmatter is ignored |
| `site` must look like a web address; `site_public` only counts as `true`/`yes`, and only with a site | A malformed site is dropped, and a misspelt `site_public` keeps the link private |
| The first paragraph of the notes is what a public page shows | Hostnames or internals written there are published once the tile is public |

Render and parse both live in `backend/app/ideafile.py`; the guidance block is the `GUIDANCE`
constant there.

### To-dos backed by issues (`(#12)`)

Any to-do on a repo-linked idea can be **promoted to a GitHub issue** — hover it and hit
*issue*. From then on the issue, not IDEA.md, owns that item:

- **The issue wins.** Opening a tile reads the repo's issues and applies each linked issue's title
  and open/closed state to its to-do. Rename an issue on GitHub and the to-do renames; close it
  and the box ticks.
- **Ticking closes it.** Toggling a promoted to-do in the app `PATCH`es the issue closed or
  open, and editing its text retitles the issue.
- **The file carries the reference**, as a trailing `(#12)`. That fixes the worst wart of the
  markdown format: plain items are identified by exact text, where a promoted one goes by number
  and can be reworded freely. Adding `(#12)` to a line by hand does the same.
- **Deleting a to-do doesn't close its issue** — it only unbinds. Tidying a tile shouldn't
  reach into someone's issue tracker.

- **The tile shows the issue, not just the sentence.** Labels, the assignee and the comment
  count are shown alongside the title and state, so an item on the board carries who has it
  and what it is filed under. All three are read-only here — the board never writes them.
- **Import goes the other way too.** *Import issues* on the to-do list adopts the repo's open
  issues as issue-backed to-dos (`POST /api/ideas/{id}/todos/import`), so a repo that already
  had a hundred issues doesn't arrive at an empty tile. Importing twice is a no-op.

One deliberate limit: opening a tile whose issues have moved on **does not commit IDEA.md** —
the file catches up on the next app-side edit. Opening a tile isn't a user action worth a
commit, and the rule that IdeaBRD only writes to a repo when someone asks it to is worth more
than a momentarily stale checkbox.

Reading pages through issues (up to ten pages) rather than reading only the newest hundred,
which used to pin a to-do bound to an old issue to whatever state it already had. Webhooks
(below) remove most of the polling anyway.

Promotion needs no `IDEA.md` opt-in: the click is the opt-in, since nothing reaches the repo
until someone asks. It uses the `repo` scope the GitHub login already requests.

### Tile logos in git (`idea_logo.<ext>`)

The tile image is repo content too, stored at the repo root next to `IDEA.md` as
`idea_logo.png` / `.jpg` / `.gif` / `.webp`:

- **Reading** — a repo carries its own artwork: link it (or drop the file in by hand) and the tile
  shows it, at `/api/ideas/{id}/logo?v=<blob sha>`. Images over 1MB are skipped.
- **Uploading** commits it to the repo, subject to the same opt-in gate as `IDEA.md`: an untracked
  repo gets no file, and the board repo holds the image instead. Uploading a different format
  replaces the old file rather than leaving two behind.
- **Deleting** it, in the app or in git, clears the tile.

## Webhooks (`/api/webhooks/github`)

Everything above pulls, which means a box ticked on GitHub sits unnoticed until someone opens
the tile. The webhook closes that gap: GitHub tells us, and it goes out over the WebSocket the app
is already holding open. Nothing is stored, so with nobody signed in there is nothing to do.

- **`issues` and `issue_comment`** reach every open board that links the repo, since two people
  may each have a tile pointing at it. A *deleted* issue leaves its to-do with the file's words.
- **`push`** re-reads `IDEA.md` and the logo, or the board, but only when the push actually touched
  them and only on the repo's default branch: a tile follows the branch it is read from, and adopting a
  feature branch's `IDEA.md` would show work that isn't merged.
- Everything else is acknowledged and dropped.

The endpoint is public by necessity, so payloads are authenticated with GitHub's HMAC signature
(`X-Hub-Signature-256`) against `GITHUB_WEBHOOK_SECRET`. **Without a secret configured the
endpoint refuses every request** — an unsigned writer into other people's boards is not a thing
to leave running because a value was forgotten. In the chart it is `backend.webhooks: true`
plus `webhook_secret` at `backend.secretPath`.

Point a repository webhook at `https://<fqdn>/api/webhooks/github`, content type
`application/json`, subscribed to *Issues*, *Issue comments* and *Pushes*.

---

## The board repo

A **board repo** holds the whole board as files — one directory per idea, no manifest:

```
.ideabrd                        format version marker
ideas/<slug>/IDEA.md            the idea
ideas/<slug>/idea_logo.png      its tile image, when it has one
```

There is deliberately no `board.yaml`. Order and colour live in each idea's own frontmatter
(`rank`, `color`), so moving a tile rewrites one file instead of the one file every device
shares. `rank` is a **fractional key** compared as text (`app/rank.py`): there is always room
to name a key strictly between two others, so a drag is one write and two devices reordering
different tiles don't conflict.

An idea that has a repository of its own is written here as a **reference** — its rank, colour
and a link — not a copy. Its notes and to-dos are tracked in that repo under its own history,
and a second copy here could only ever drift from it.

- **Set it up** from the *Board repo* panel: create a fresh repo or use an existing one. A repo that
  already holds something else is only used after a second, explicit yes.
- **One edit, one commit**, built on the branch's current head; if the head moves first, the edit is
  applied again to what is there now. Only `ideas/`, `.ideabrd` and the README below are ever
  written (`app/store.py`), and an edit that changes nothing commits nothing.
- **Ids are hashed from slugs** by the same arithmetic in Python, TypeScript and Kotlin, so
  `/ideas/759392415` means the same tile on the site and in the app.

The repo's README is written by the app and explains the layout to whoever opens it — but only
when there is no README, or the one there carries our sentinel, or it is still the stub GitHub
left on creation. Anything else is somebody's own README and is left where it is.

---

## Android

`android/` packages the same SvelteKit front end as an Android app with Capacitor, and points
it at a **git checkout instead of the API**. There is no server involved once it is set up.

- **The format is ported, not reimplemented.** `android/core` is plain Kotlin — `IdeaFile.kt`,
  `Rank.kt`, `BoardRepo.kt`, `IdeaMerge.kt` — a port of the Python modules of the same names.
  Both renderers are asserted against the golden files in `fixtures/idea-files/`, so a
  divergence fails a build rather than showing up as a board that changes when you change
  device.
- **Sign-in is GitHub's device flow.** An app distributed to people cannot keep a client
  secret, so it shows a short code to type at `github.com/login/device`. The token is stored
  encrypted under an Android Keystore key and never crosses back over the bridge.
- **Sync is fetch, merge, push**, with conflicts in an `IDEA.md` resolved by the same semantic
  merge the server uses. A conflict in anything else is reported, not guessed at.
- **Ideas that live in their own repo are fetched too.** The board records only where such an
  idea is, so the app clones that repository on request and then reads and writes its `IDEA.md`
  directly. Issues behind `(#12)` to-dos are pulled and cached, so an item's title and state
  come from GitHub and ticking its box closes the issue — offline, from the last fetch.
- **Released by GitHub Actions.** `git tag v0.2.0 && git push origin v0.2.0` builds, signs and
  attaches an APK to a GitHub Release (`.github/workflows/android-release.yaml`).

See [`android/README.md`](android/README.md) for how to build it and what it doesn't do yet.

---

## Backups

There is nothing here to back up: the board is a git repo on GitHub, and every clone of it (the
Android app keeps one) is a full copy with its history.

---

## Tests

```bash
cd backend && pytest              # the API against an in-memory GitHub
cd android && ./gradlew :core:test  # the Kotlin port, against the shared fixtures
cd frontend && npm run check      # types
```

The backend suite runs against `tests/fakegithub.py`, which holds repositories in memory and
refuses what GitHub refuses. Canned responses agree with whatever the code believes, which is how a
publisher once shipped green and could not make its first commit: GitHub rejects every git data
write to a repo with no commits, and no mock had ever said so. `backend/tests/live/` talks to the
real API: it creates a throwaway repo, runs a board through its life in it, reads it back and
deletes the repo. It is skipped unless `IDEABRD_GITHUB_TOKEN` is set, and runs weekly in CI
(`.github/workflows/github-live-test.yaml`).

---

## Verifying a deployment

```bash
kubectl -n ideabrd get externalsecrets,pods,ingress
# ESO secrets?   ExternalSecrets show SecretSynced=True
curl -k https://<frontend.fqdn>/api/health      # {"status":"ok",...}
```

Open the host, sign in, create an idea, add to-dos, link a repo (`owner/name`) and confirm the
GitHub panel shows live stars/issues/last-push.

---

## Roadmap / deferred

The board's own to-do list is [`IDEA.md`](IDEA.md) — it is the tracker, and it is what the tile
for this project shows. The larger threads:

- **The Android app on real hardware.** CI builds and packages it and the shared core is well
  covered, but JGit's behaviour on a device — large clones, storage, background limits — has not
  been exercised on one.
- **GitHub Projects v2**: decided against, for reasons worth not rediscovering. See
  [`docs/github-projects-v2.md`](docs/github-projects-v2.md).

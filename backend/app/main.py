from __future__ import annotations

from fastapi import FastAPI, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware
from starlette.websockets import WebSocketDisconnect

from app.auth import session_of
from app.config import settings
from app.github import GitHubError
from app.realtime import manager
from app.routers import auth, board, ideas, public, repos, todos, webhooks

app = FastAPI(title="IdeaBRD API", version="0.2.0")

# Signed, httpOnly cookie. It holds an opaque session id and which repo is the
# board; the GitHub token stays in this process (see app.sessions).
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    https_only=settings.cookie_secure,
    same_site="lax",
)

# In dev the SPA runs on a different origin (Vite) and needs credentialed CORS.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(ideas.router)
app.include_router(todos.router)
app.include_router(repos.router)
app.include_router(board.router)
app.include_router(webhooks.router)
app.include_router(public.router)


@app.exception_handler(GitHubError)
async def github_failed(_request: Request, exc: GitHubError) -> JSONResponse:
    """GitHub is the storage, so its failures are this app's to explain."""
    return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)


@app.get("/api/health", tags=["meta"])
async def health():
    # Deliberately not a check on GitHub: restarting this pod wouldn't fix it,
    # and would sign everyone out.
    return {"status": "ok"}


@app.websocket("/api/ws")
async def ws(websocket: WebSocket):
    """Live-update channel. Authenticated via the session cookie (same-origin)."""
    session = session_of(websocket)
    if session is None:
        await websocket.close(code=1008)
        return
    login = session.login
    await manager.connect(login, websocket)
    try:
        while True:
            # We don't expect client messages; this keeps the socket open.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        manager.disconnect(login, websocket)

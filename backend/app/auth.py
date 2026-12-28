"""Signing in with GitHub, and who a request comes from.

GitHub is the only way in, because the sign-in *is* the storage: the token it
grants is what reads and writes the board. Another provider could say who
somebody is and still leave the server unable to show them anything.
"""

from __future__ import annotations

from authlib.integrations.starlette_client import OAuth
from fastapi import HTTPException, status
from starlette.requests import HTTPConnection

from app import sessions
from app.boardrepo import MARKER_FILE
from app.config import settings
from app.github import GitHubError, fetch_repo, get_file
from app.sessions import Session

SESSION_KEY = "sid"
# Which repo this browser's person last chose. Not a secret, and the one thing
# worth remembering across a restart, so it rides in the signed cookie.
BOARD_KEY = "board"
DEFAULT_BOARD_NAME = "ideabrd-board"

oauth = OAuth()
if settings.github_oauth_enabled:
    oauth.register(
        name="github",
        client_id=settings.github_client_id,
        client_secret=settings.github_client_secret,
        access_token_url="https://github.com/login/oauth/access_token",
        authorize_url="https://github.com/login/oauth/authorize",
        api_base_url="https://api.github.com/",
        client_kwargs={"scope": settings.github_scope},
    )


def session_of(conn: HTTPConnection) -> Session | None:
    return sessions.get(conn.session.get(SESSION_KEY))


async def current_session(conn: HTTPConnection) -> Session:
    """The signed-in session, or 401."""
    session = session_of(conn)
    if session is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated")
    return session


def remember_board(conn: HTTPConnection, session: Session) -> None:
    if session.board_repo:
        conn.session[BOARD_KEY] = {
            "login": session.login,
            "repo": session.board_repo,
            "branch": session.board_branch,
        }
    else:
        conn.session.pop(BOARD_KEY, None)


async def find_board(conn: HTTPConnection, session: Session) -> None:
    """Work out which repo is this person's board, if any.

    What this browser last used, then the board the server is configured for if
    it is theirs, then the name the app gives new boards. A guess only counts
    if the repo carries the board marker.
    """
    remembered = conn.session.get(BOARD_KEY) or {}
    candidates = []
    if remembered.get("login") == session.login and remembered.get("repo"):
        candidates.append(remembered["repo"])
    if settings.board_repo.lower().startswith(f"{session.login.lower()}/"):
        candidates.append(settings.board_repo)
    candidates.append(f"{session.login}/{DEFAULT_BOARD_NAME}")
    for repo in dict.fromkeys(candidates):
        try:
            if await get_file(repo, MARKER_FILE, token=session.token) is None:
                continue
            info = await fetch_repo(repo, token=session.token)
        except GitHubError:
            continue  # the page then offers to choose one, which beats no sign-in
        session.board_repo = info.full_name
        session.board_branch = info.default_branch
        break
    remember_board(conn, session)


async def sign_in(conn: HTTPConnection, session: Session) -> None:
    await find_board(conn, session)
    sessions.drop(conn.session.get(SESSION_KEY))
    conn.session[SESSION_KEY] = sessions.create(session)

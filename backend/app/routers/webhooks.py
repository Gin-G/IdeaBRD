"""GitHub webhooks: changes made on GitHub reaching the board on their own.

Everything else in this app pulls. Opening a tile fetches IDEA.md and the
issues behind its to-dos, which means a box ticked on GitHub sits there
unnoticed until somebody happens to look. A webhook closes that gap for a board
that is open: GitHub tells us, we look again, and the page hears about it over
the WebSocket it is already holding, so an issue closed on a phone reaches an
open board in a second. With nobody signed in there is nothing to do, because
nothing is stored: whoever comes next reads git as it is then.

Only what can change a tile is handled: ``issues`` and ``issue_comment`` for the
to-dos behind it, ``push`` for IDEA.md, the logo and the board repo itself.

The endpoint is public by necessity, so the payload is authenticated the only
way GitHub offers: an HMAC of the raw body under a shared secret. Without a
secret configured the endpoint refuses to run at all rather than trusting
whatever arrives — an unauthenticated writer into other people's boards is not
a feature worth having by default.
"""

from __future__ import annotations

import hashlib
import hmac

from fastapi import APIRouter, Header, HTTPException, Request, status

from app import linked, sessions
from app.config import settings
from app.github import issue_from_payload
from app.realtime import notify_board, notify_idea
from app.repo_ref import InvalidRepoRef, normalize_repo
from app.schemas import WebhookResult
from app.sessions import Session
from app.store import cached_board, id_for

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

SIGNATURE_HEADER = "X-Hub-Signature-256"
# Actions that can change what a tile shows. Anything else (locked, pinned,
# milestoned) is acknowledged and dropped.
ISSUE_ACTIONS = frozenset(
    [
        "opened",
        "edited",
        "closed",
        "reopened",
        "deleted",
        "labeled",
        "unlabeled",
        "assigned",
        "unassigned",
    ]
)
COMMENT_ACTIONS = frozenset(["created", "deleted", "edited"])
# Files whose change means the tile itself moved. A push touching neither is
# ordinary development and costs nothing.
WATCHED_PREFIXES = ("IDEA.md", "idea_logo.")


def verify_signature(body: bytes, signature: str | None) -> None:
    """Reject anything not signed with the configured secret."""
    if not settings.github_webhook_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhooks are not configured on this server",
        )
    expected = (
        "sha256="
        + hmac.new(
            settings.github_webhook_secret.encode(), body, hashlib.sha256
        ).hexdigest()
    )
    if not signature or not hmac.compare_digest(expected, signature):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Bad signature"
        )


def _repo_of(payload: dict) -> str | None:
    full_name = (payload.get("repository") or {}).get("full_name")
    if not full_name:
        return None
    try:
        return normalize_repo(full_name)
    except InvalidRepoRef:
        return None


def _people() -> list[Session]:
    """One session per person and board. Two browsers share their caches."""
    return list(
        {
            (s.login.lower(), s.board_repo.lower()): s
            for s in sessions.signed_in()
            if s.board_repo
        }.values()
    )


def _ideas_on(s: Session, repo: str) -> list[int]:
    """Ideas on this person's board, as last read, that live in ``repo``."""
    board = cached_board(s.board_repo or "", s.board_branch)
    if board is None:
        return []
    return [
        id_for(t.slug) for t in board.tiles if (t.file.repo or "").lower() == repo.lower()
    ]


async def _handle_issue(repo: str, payload: dict) -> int:
    """Note what an issue now says, for everyone with a tile on its repo."""
    data = payload.get("issue") or {}
    if "number" not in data:
        return 0
    issue = issue_from_payload(data)
    touched = 0
    for s in _people():
        ideas = _ideas_on(s, repo)
        if not ideas:
            continue
        if payload.get("action") == "deleted":
            linked.forget_issue(s.login, repo, issue.number)
        else:
            linked.remember_issue(s.login, repo, issue)
        for idea_id in ideas:
            await notify_idea(s.login, idea_id)
        touched += len(ideas)
    return touched


def _touches_tile(payload: dict) -> bool:
    for commit in payload.get("commits") or ():
        for path in (
            *(commit.get("added") or ()),
            *(commit.get("modified") or ()),
            *(commit.get("removed") or ()),
        ):
            if path.startswith(WATCHED_PREFIXES):
                return True
    return False


async def _handle_push(repo: str, payload: dict) -> int:
    """Look again at a repo that was pushed to, and say so if a tile moved.

    Only the default branch: adopting a feature branch's IDEA.md would make the
    board show work that isn't merged.
    """
    default = (payload.get("repository") or {}).get("default_branch") or "main"
    if payload.get("ref") not in (None, f"refs/heads/{default}"):
        return 0
    touched = 0
    for s in _people():
        if (s.board_repo or "").lower() == repo.lower():
            board = cached_board(s.board_repo or "", s.board_branch)
            # Our own commits come back as pushes too, and are already shown.
            if board is None or board.commit != payload.get("after"):
                await notify_board(s.login)
                touched += 1
        ideas = _ideas_on(s, repo) if _touches_tile(payload) else []
        if not ideas:
            continue
        before = linked.known(s.login, repo)
        now = await linked.read(s.login, repo, token=s.token, fresh=True)
        if now.error or (
            before is not None
            and (before.sha, before.logo_sha) == (now.sha, now.logo_sha)
        ):
            continue
        for idea_id in ideas:
            await notify_idea(s.login, idea_id)
        touched += len(ideas)
    return touched


@router.post("/github", response_model=WebhookResult)
async def github_webhook(
    request: Request,
    x_github_event: str = Header(default=""),
    x_hub_signature_256: str | None = Header(default=None),
):
    """Receive a GitHub webhook and push what it changed to open boards."""
    body = await request.body()
    verify_signature(body, x_hub_signature_256)
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Body is not JSON"
        ) from exc

    if x_github_event == "ping":
        return WebhookResult(event="ping", handled=True)

    repo = _repo_of(payload)
    if repo is None:
        return WebhookResult(event=x_github_event)

    action = payload.get("action")
    if (x_github_event == "issues" and action in ISSUE_ACTIONS) or (
        x_github_event == "issue_comment" and action in COMMENT_ACTIONS
    ):
        ideas = await _handle_issue(repo, payload)
    elif x_github_event == "push":
        ideas = await _handle_push(repo, payload)
    else:
        return WebhookResult(event=x_github_event)
    return WebhookResult(event=x_github_event, handled=True, ideas=ideas)

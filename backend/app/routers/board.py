"""The board repo: the one repository that is the board.

There is nothing to publish and nothing to compare. A person points the app at
a repo, or has one made, and from then on that is what they read and write.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import current_session, remember_board
from app.boardrepo import (
    MARKER_FILE,
    README_FILE,
    REPO_DESCRIPTION,
    github_stub_readmes,
)
from app.github import create_repo, fetch_repo, list_orgs, whoami
from app.realtime import notify_board
from app.schemas import BoardInit, BoardOut, BoardOwner, BoardOwnersOut, BoardRepoUpdate
from app.sessions import Session
from app.store import (
    Board,
    blob_sha,
    cached_board,
    commit_board,
    marker_content,
    new_client,
    read_board,
)

router = APIRouter(prefix="/api/board", tags=["board"])


def _out(s: Session) -> BoardOut:
    if not s.board_repo:
        return BoardOut()
    board = cached_board(s.board_repo, s.board_branch)
    return BoardOut(
        board_repo=s.board_repo,
        board_branch=s.board_branch,
        board_commit_sha=board.commit if board else None,
    )


def _is_blank(board: Board) -> bool:
    """Whether a repo holds nothing but what GitHub put there on creation."""
    stubs = {blob_sha(r) for r in github_stub_readmes(board.repo)}
    return all(p == README_FILE and s in stubs for p, s in board.tree.items())


async def _adopt(request: Request, s: Session, repo: str, branch: str, opt_in: bool) -> None:
    """Make a repo this person's board, marking it as one if it isn't yet."""
    async with new_client() as client:
        board = await read_board(repo, branch, token=s.token, client=client)
        if MARKER_FILE not in board.tree:
            if not opt_in and not _is_blank(board):
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    "That repo already holds files and isn't a board yet",
                )
            await commit_board(
                repo,
                branch,
                lambda _board: {MARKER_FILE: marker_content()},
                "Start an IdeaBRD board (via IdeaBRD)",
                token=s.token,
                login=s.login,
                client=client,
            )
    s.board_repo, s.board_branch = repo, branch
    s.seen.clear()
    remember_board(request, s)
    await notify_board(s.login)


@router.get("", response_model=BoardOut)
async def get_board(s: Session = Depends(current_session)):
    return _out(s)


@router.put("", response_model=BoardOut)
async def set_board_repo(
    payload: BoardRepoUpdate, request: Request, s: Session = Depends(current_session)
):
    """Use an existing repo as the board, or forget the current one."""
    if payload.board_repo is None:
        s.board_repo, s.board_branch = None, "main"
        s.seen.clear()
        remember_board(request, s)
        return _out(s)
    # Looked up rather than taken on trust, both to fail on a typo and because
    # the default branch isn't always "main".
    info = await fetch_repo(payload.board_repo, token=s.token)
    await _adopt(request, s, info.full_name, info.default_branch, payload.opt_in)
    return _out(s)


@router.get("/owners", response_model=BoardOwnersOut)
async def board_owners(s: Session = Depends(current_session)):
    """Accounts a repo could be created under: the user, plus their orgs."""
    login, scopes = await whoami(s.token)
    orgs = await list_orgs(s.token) if "read:org" in scopes else []
    return BoardOwnersOut(
        owners=[BoardOwner(login=login, kind="user")]
        + [BoardOwner(login=o, kind="org") for o in orgs],
        orgs_visible="read:org" in scopes,
    )


@router.post("/init", response_model=BoardOut)
async def init_board(payload: BoardInit, request: Request, s: Session = Depends(current_session)):
    """Create a repo and make it the board. It is new, so there is nothing to ask."""
    full_name, branch = await create_repo(
        payload.name,
        org=payload.org or None,
        private=payload.private,
        description=REPO_DESCRIPTION,
        token=s.token,
    )
    await _adopt(request, s, full_name, branch, opt_in=True)
    return _out(s)

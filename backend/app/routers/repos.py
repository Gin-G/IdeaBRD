from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app import ideas
from app.auth import current_session
from app.github import fetch_repo, list_pulls
from app.schemas import GitHubRepoOut, PullRequestOut
from app.sessions import Session
from app.store import new_client

router = APIRouter(prefix="/api/ideas", tags=["github"])


async def _repo(s: Session, idea_id: int) -> str:
    async with new_client() as client:
        view = await ideas.find(s, idea_id, client, fresh=False)
    if not view.repo:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Idea has no linked GitHub repo")
    return view.repo


@router.get("/{idea_id}/github", response_model=GitHubRepoOut)
async def idea_github(idea_id: int, s: Session = Depends(current_session)):
    """Live GitHub data for the repo linked to an idea."""
    return await fetch_repo(await _repo(s, idea_id), token=s.token)


@router.get("/{idea_id}/pulls", response_model=list[PullRequestOut])
async def idea_pulls(idea_id: int, s: Session = Depends(current_session)):
    """Open pull requests on the idea's repo, which is where people collaborate on it."""
    pulls = await list_pulls(await _repo(s, idea_id), token=s.token)
    return [PullRequestOut(**vars(p)) for p in pulls]

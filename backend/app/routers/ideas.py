from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import Response

from app import ideas
from app.auth import current_session
from app.logos import ALLOWED_LOGO_TYPES, MAX_LOGO_BYTES
from app.realtime import notify_board, notify_idea
from app.schemas import (
    IdeaCreate,
    IdeaOut,
    IdeaRepoInit,
    IdeaSummary,
    IdeaUpdate,
    ReorderItem,
)
from app.sessions import Session
from app.store import new_client

router = APIRouter(prefix="/api/ideas", tags=["ideas"])


@router.get("", response_model=list[IdeaSummary])
async def list_ideas(s: Session = Depends(current_session)):
    """The board, in order. Empty until there is a board repo."""
    async with new_client() as client:
        return [ideas.summary(v) for v in await ideas.views(s, client)]


@router.post("", response_model=IdeaOut, status_code=status.HTTP_201_CREATED)
async def create_idea(payload: IdeaCreate, s: Session = Depends(current_session)):
    async with new_client() as client:
        view = await ideas.create(s, payload.model_dump(), client)
    await notify_board(s.login)
    return ideas.out(s, view)


@router.patch("/reorder", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_ideas(items: list[ReorderItem], s: Session = Depends(current_session)):
    async with new_client() as client:
        await ideas.reorder(s, {i.id: i.position for i in items}, client)
    await notify_board(s.login)


@router.get("/{idea_id}", response_model=IdeaOut)
async def get_idea(idea_id: int, s: Session = Depends(current_session)):
    async with new_client() as client:
        return ideas.out(s, await ideas.find(s, idea_id, client))


@router.post("/{idea_id}/sync", response_model=IdeaOut)
async def sync_idea(idea_id: int, init: bool = False, s: Session = Depends(current_session)):
    """Read the idea's repo again. With init=true, give it the IDEA.md it lacks."""
    async with new_client() as client:
        view = await ideas.find(s, idea_id, client)
        if not view.repo or view.linked is None:
            raise ideas.bad_request("Idea has no linked GitHub repo")
        if init and not view.tracked and view.linked.error is None:
            view = await ideas.start_tracking(s, view, client)
            await notify_idea(s.login, idea_id)
        return ideas.out(s, view)


@router.patch("/{idea_id}", response_model=IdeaOut)
async def update_idea(idea_id: int, payload: IdeaUpdate, s: Session = Depends(current_session)):
    async with new_client() as client:
        view = await ideas.update(s, idea_id, payload.model_dump(exclude_unset=True), client)
    result = ideas.out(s, view)
    await notify_idea(s.login, idea_id)
    return result


@router.delete("/{idea_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_idea(idea_id: int, s: Session = Depends(current_session)):
    async with new_client() as client:
        await ideas.delete(s, idea_id, client)
    await notify_idea(s.login, idea_id, "deleted")


@router.post("/{idea_id}/repo", response_model=IdeaOut)
async def give_idea_a_repo(
    idea_id: int, payload: IdeaRepoInit, s: Session = Depends(current_session)
):
    """Create a repository for an idea the board holds, and move it in.

    This is what sharing an idea means: the repo is the thing people are added
    to, and branches and review happen there.
    """
    async with new_client() as client:
        view, error = await ideas.give_repo(
            s, idea_id, payload.name, payload.org or None, payload.private, client
        )
    result = ideas.out(s, view, error)
    await notify_idea(s.login, idea_id)
    return result


# ---- Tile logo ----


@router.put("/{idea_id}/logo", response_model=IdeaOut)
async def upload_logo(
    idea_id: int, file: UploadFile = File(...), s: Session = Depends(current_session)
):
    """Commit an image as the tile logo, beside the IDEA.md it belongs to."""
    if file.content_type not in ALLOWED_LOGO_TYPES:
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            f"Unsupported image type: {file.content_type or 'unknown'}",
        )
    data = await file.read(MAX_LOGO_BYTES + 1)
    if len(data) > MAX_LOGO_BYTES:
        raise HTTPException(413, "Image must be 1MB or smaller")
    if not data:
        raise ideas.bad_request("Empty upload")
    async with new_client() as client:
        view = await ideas.set_logo(s, idea_id, (data, file.content_type), client)
    result = ideas.out(s, view)
    await notify_idea(s.login, idea_id)
    return result


@router.get("/{idea_id}/logo")
async def get_logo(idea_id: int, s: Session = Depends(current_session)):
    async with new_client() as client:
        data, content_type = await ideas.read_logo(s, idea_id, client)
    return Response(
        content=data,
        media_type=content_type,
        # Safe to cache hard: logo_url carries the blob's own hash.
        headers={
            "Cache-Control": "private, max-age=31536000",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete("/{idea_id}/logo", response_model=IdeaOut)
async def delete_logo(idea_id: int, s: Session = Depends(current_session)):
    async with new_client() as client:
        view = await ideas.set_logo(s, idea_id, None, client)
    result = ideas.out(s, view)
    await notify_idea(s.login, idea_id)
    return result

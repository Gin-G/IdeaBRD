from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, status

from app import ideas
from app.auth import current_session
from app.realtime import notify_idea
from app.schemas import ImportIssuesOut, TodoCreate, TodoOut, TodoUpdate
from app.sessions import Session
from app.store import new_client

router = APIRouter(prefix="/api", tags=["todos"])


@router.get("/ideas/{idea_id}/todos", response_model=list[TodoOut])
async def list_todos(idea_id: int, s: Session = Depends(current_session)):
    async with new_client() as client:
        return ideas.todos_out(s, await ideas.find(s, idea_id, client))


@router.post(
    "/ideas/{idea_id}/todos", response_model=TodoOut, status_code=status.HTTP_201_CREATED
)
async def create_todo(idea_id: int, payload: TodoCreate, s: Session = Depends(current_session)):
    async with new_client() as client:
        todo = await ideas.add_todo(s, idea_id, payload.text, client)
    await notify_idea(s.login, idea_id)
    return todo


@router.patch("/todos/{todo_id}", response_model=TodoOut)
async def update_todo(todo_id: int, payload: TodoUpdate, s: Session = Depends(current_session)):
    async with new_client() as client:
        view, todo = await ideas.update_todo(
            s, todo_id, payload.model_dump(exclude_unset=True), client
        )
    await notify_idea(s.login, view.tile.id)
    return todo


@router.post("/todos/{todo_id}/issue", response_model=TodoOut)
async def promote_todo_to_issue(todo_id: int, s: Session = Depends(current_session)):
    """Open a GitHub issue for this to-do. The click is the opt-in."""
    async with new_client() as client:
        view, todo = await ideas.promote_todo(s, todo_id, client)
    await notify_idea(s.login, view.tile.id)
    return todo


@router.delete("/todos/{todo_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_todo(todo_id: int, s: Session = Depends(current_session)):
    async with new_client() as client:
        view = await ideas.delete_todo(s, todo_id, client)
    await notify_idea(s.login, view.tile.id)


@router.post("/ideas/{idea_id}/todos/import", response_model=ImportIssuesOut)
async def import_repo_issues(
    idea_id: int,
    state: Literal["open", "closed", "all"] = "open",
    s: Session = Depends(current_session),
):
    """Adopt the linked repo's issues as to-dos. Open ones by default: closed
    issues are history, and a board is for what is still in flight."""
    async with new_client() as client:
        view, added = await ideas.import_issues(s, idea_id, state, client)
    if added:
        await notify_idea(s.login, idea_id)
    return ImportIssuesOut(imported=added, todos=ideas.todos_out(s, view))

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.ideafile import normalize_site
from app.repo_ref import InvalidRepoRef, normalize_repo


def _normalized_repo(value: str | None) -> str | None:
    """Store repos as 'owner/name'; treat blank as unlinked."""
    if value is None or not value.strip():
        return None
    try:
        return normalize_repo(value)
    except InvalidRepoRef as exc:
        raise ValueError(str(exc)) from exc


def _normalized_site(value: str | None) -> str | None:
    """Store a site as a full https URL; blank clears it, junk is refused.

    The file parser drops a bad site silently, because a hand-edited file
    shouldn't fail as a whole. Someone typing into the form should be told.
    """
    if value is None or not value.strip():
        return None
    site = normalize_site(value)
    if site is None:
        raise ValueError("Site must be a web address, like example.com or https://example.com/app")
    return site


class UserOut(BaseModel):
    login: str
    email: str
    name: str | None = None
    avatar_url: str | None = None


# ---- Todos ----


class TodoOut(BaseModel):
    id: int
    text: str
    done: bool
    position: int
    # Set once the to-do has been promoted to an issue in the idea's repo, or
    # imported from one. Mirrored from GitHub and read-only here.
    github_issue_number: int | None = None
    github_issue_url: str | None = None
    github_issue_labels: list[str] | None = None
    github_issue_assignee: str | None = None
    github_issue_comments: int | None = None


class TodoCreate(BaseModel):
    text: str = Field(min_length=1, max_length=500)


class TodoUpdate(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=500)
    done: bool | None = None
    position: int | None = None


# ---- Ideas ----

# What an IDEA.md can hold. Anything else would be written, then dropped the
# next time the file was read.
Status = Literal["idea", "active", "paused", "done"]
COLOR = r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$"


class IdeaBase(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    notes: str = ""
    status: Status = "idea"
    progress: int = Field(default=0, ge=0, le=100)
    color: str = Field(default="#6366f1", pattern=COLOR)
    public: bool = False
    site: str | None = None
    site_public: bool = False
    github_repo: str | None = None

    _normalize_github_repo = field_validator("github_repo")(_normalized_repo)
    _normalize_site = field_validator("site")(_normalized_site)


class IdeaCreate(IdeaBase):
    pass


class IdeaUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    notes: str | None = None
    status: Status | None = None
    progress: int | None = Field(default=None, ge=0, le=100)
    color: str | None = Field(default=None, pattern=COLOR)
    public: bool | None = None
    site: str | None = None
    site_public: bool | None = None
    github_repo: str | None = None

    _normalize_github_repo = field_validator("github_repo")(_normalized_repo)
    _normalize_site = field_validator("site")(_normalized_site)


class IdeaSummary(BaseModel):
    """Lightweight shape used for the board grid (no notes/todos payload)."""

    id: int
    title: str
    status: str
    progress: int
    color: str
    public: bool = False
    logo_url: str | None = None
    github_repo: str | None = None
    position: int


class IdeaOut(IdeaSummary):
    notes: str = ""
    site: str | None = None
    site_public: bool = False
    todos: list[TodoOut] = []
    # For an idea with a repo: when its IDEA.md was last read, why the last
    # attempt failed, and whether the repo has no IDEA.md yet.
    git_synced_at: datetime | None = None
    git_sync_error: str | None = None
    git_file_missing: bool = False


class ReorderItem(BaseModel):
    id: int
    position: int


# ---- GitHub ----


class PullRequestOut(BaseModel):
    """An open pull request on an idea's repo — where its collaboration happens."""

    number: int
    title: str
    html_url: str
    author: str | None = None
    draft: bool = False
    updated_at: str | None = None


class ImportIssuesOut(BaseModel):
    """Result of adopting a repo's issues as to-dos."""

    imported: int = 0
    todos: list[TodoOut] = Field(default_factory=list)


class IdeaRepoInit(BaseModel):
    """Give a note-only idea a repository of its own."""

    name: str = Field(min_length=1, max_length=100)
    org: str | None = None
    private: bool = True


class WebhookResult(BaseModel):
    """What a webhook delivery did, echoed back into GitHub's delivery log."""

    event: str
    # False for an event we take no interest in; the delivery still succeeded.
    handled: bool = False
    ideas: int = 0


class GitHubRepoOut(BaseModel):
    full_name: str
    html_url: str
    description: str | None = None
    stars: int
    open_issues: int
    forks: int
    language: str | None = None
    default_branch: str
    pushed_at: str | None = None
    last_commit_message: str | None = None


# ---- Board repo ----


class BoardOut(BaseModel):
    """Where a person's board is. Null means they haven't got one yet."""

    board_repo: str | None = None
    board_branch: str | None = None
    board_commit_sha: str | None = None


class BoardRepoUpdate(BaseModel):
    # Blank forgets the board, leaving the repo as it is.
    board_repo: str | None = None
    # Accept a repo that already holds files but isn't a board.
    opt_in: bool = False

    _normalize = field_validator("board_repo")(_normalized_repo)


class BoardOwner(BaseModel):
    """Somewhere a board repo could be created."""

    login: str
    kind: str  # "user" | "org"


class BoardOwnersOut(BaseModel):
    owners: list[BoardOwner] = Field(default_factory=list)
    # False when the GitHub login predates the read:org scope, in which case
    # only the personal account is listed and reconnecting adds the rest.
    orgs_visible: bool = True


class BoardInit(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    # Blank/None means the user's own account rather than an organisation.
    org: str | None = None
    private: bool = True

"""What can be done to an idea, wherever it happens to live.

An idea is held in one of three ways, and the rest of the app shouldn't care:

- **held**: the board repo has the whole idea, because nowhere else does;
- **linked**: the board repo has a reference, and the idea is the IDEA.md in a
  repository of its own;
- **waiting**: it names a repository that has no IDEA.md yet. The board keeps
  the whole idea *and* the pointer, so nothing typed is lost while its owner
  decides whether to add the file.

``View`` is an idea resolved to its content, and every operation here takes a
session, changes git, and returns the idea as it then stands. There is no
second copy to bring into line afterwards, which is the point.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace

import httpx
from fastapi import HTTPException, status

from app import linked
from app.boardrepo import idea_file_path, logo_path, unique_slug
from app.github import GitHubError, Issue, create_issue, create_repo, update_issue
from app.ideafile import (
    ParsedIdeaFile,
    ParsedTodo,
    render_idea_file,
    render_reference_file,
)
from app.ideamerge import merge_notes
from app.linked import NOTE, Linked
from app.logos import content_type_for_path, logo_path_for
from app.rank import between, repair
from app.schemas import IdeaOut, IdeaSummary, TodoOut
from app.sessions import Session
from app.store import Board, Changes, Tile, commit_board, read_blob, read_board

DEFAULT_COLOR = "#6366f1"
CONTENT_FIELDS = ("title", "notes", "status", "progress", "site", "site_public")


@dataclass
class View:
    """An idea, resolved to its content."""

    tile: Tile
    position: int
    content: ParsedIdeaFile
    linked: Linked | None = None
    issues_error: str | None = None

    @property
    def slug(self) -> str:
        return self.tile.slug

    @property
    def repo(self) -> str | None:
        return self.tile.file.repo

    @property
    def tracked(self) -> bool:
        """Whether the idea's own repo holds it, rather than the board."""
        return self.linked is not None and self.linked.file is not None

    @property
    def title(self) -> str:
        return self.content.title or (self.repo or self.slug).split("/")[-1]

    @property
    def logo(self) -> tuple[str, str] | None:
        """(repo, blob sha) of the tile image; the repo is "" for the board."""
        if self.linked is not None and self.linked.logo_sha:
            return self.linked.repo, self.linked.logo_sha
        if self.tile.logo_sha:
            return "", self.tile.logo_sha
        return None


def not_found(what: str = "Idea") -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, f"{what} not found")


def bad_request(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_400_BAD_REQUEST, detail)


def _is_reference(file: ParsedIdeaFile) -> bool:
    """A pointer to a repo and nothing else, as opposed to a waiting idea."""
    return file.repo is not None and file.status is None


# ---- Reading ----


def _board_repo(s: Session) -> str:
    if not s.board_repo:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Set up a board repo first: it is where ideas are kept"
        )
    return s.board_repo


async def _board(s: Session, client: httpx.AsyncClient) -> Board:
    return await read_board(_board_repo(s), s.board_branch, token=s.token, client=client)


async def _view(
    s: Session, board: Board, tile: Tile, client: httpx.AsyncClient, *, fresh: bool = False
) -> View:
    position = next(i for i, t in enumerate(board.tiles) if t.slug == tile.slug)
    if not tile.file.repo:
        return View(tile, position, tile.file)
    home = await linked.read(s.login, tile.file.repo, token=s.token, fresh=fresh, client=client)
    if home.file is not None:
        content = home.file
    elif _is_reference(tile.file):
        content = ParsedIdeaFile()
    else:
        content = tile.file
    view = View(tile, position, content, home)
    if fresh and any(t.issue for t in content.todos):
        try:
            await linked.issues_for(s.login, tile.file.repo, token=s.token, client=client)
        except GitHubError as exc:
            view.issues_error = str(exc)
    return view


async def views(s: Session, client: httpx.AsyncClient) -> list[View]:
    """The whole board, in order."""
    if not s.board_repo:
        return []
    board = await _board(s, client)
    return list(await asyncio.gather(*(_view(s, board, t, client) for t in board.tiles)))


async def find(
    s: Session, idea_id: int, client: httpx.AsyncClient, *, fresh: bool = True
) -> View:
    board = await _board(s, client)
    tile = board.by_id(idea_id)
    if tile is None:
        raise not_found()
    return await _view(s, board, tile, client, fresh=fresh)


async def _again(s: Session, slug: str, client: httpx.AsyncClient, board: Board | None = None) -> View:
    """The idea after a write, from what the write left in memory."""
    board = board or await _board(s, client)
    tile = board.by_slug(slug)
    if tile is None:
        raise not_found()
    return await _view(s, board, tile, client)


# ---- To-dos ----


def _with_issue(s: Session, view: View, todo: ParsedTodo) -> tuple[ParsedTodo, Issue | None]:
    if todo.issue is None or not view.repo:
        return todo, None
    issue = linked.known_issues(s.login, view.repo).get(todo.issue)
    if issue is None:
        return todo, None
    return ParsedTodo(issue.title or todo.text, issue.state == "closed", todo.issue), issue


def todo_ids(slug: str, todos: list[ParsedTodo]) -> list[int]:
    """An id per to-do that survives its neighbours moving or being deleted.

    The file gives a to-do no identity but its issue number or its text, so the
    id is hashed from that rather than from its position: an id held by an open
    page must not come to mean the next item along. Repeats are numbered. 52
    bits, because the browser keeps these in a double.
    """
    counts: dict[str, int] = {}
    out = []
    for todo in todos:
        key = f"#{todo.issue}" if todo.issue is not None else f"={todo.text}"
        counts[key] = counts.get(key, 0) + 1
        digest = hashlib.sha256(f"{slug}\n{counts[key]}\n{key}".encode()).digest()
        out.append((int.from_bytes(digest[:7], "big") >> 4) or 1)
    return out


def todos_out(s: Session, view: View) -> list[TodoOut]:
    out = []
    ids = todo_ids(view.slug, view.content.todos)
    for index, (todo_id, raw) in enumerate(zip(ids, view.content.todos)):
        todo, issue = _with_issue(s, view, raw)
        number = todo.issue if view.repo else None
        if todo.issue and not view.repo:
            # No repo for it to refer to, so it is just part of the text.
            todo = todo._replace(text=f"{todo.text} (#{todo.issue})")
        out.append(
            TodoOut(
                id=todo_id,
                text=todo.text,
                done=todo.done,
                position=index,
                github_issue_number=number,
                github_issue_url=(
                    f"https://github.com/{view.repo}/issues/{number}" if number else None
                ),
                github_issue_labels=list(issue.labels) if issue else None,
                github_issue_assignee=issue.assignee if issue else None,
                github_issue_comments=issue.comments if issue else None,
            )
        )
    return out


async def find_todo(
    s: Session, todo_id: int, client: httpx.AsyncClient
) -> tuple[View, ParsedTodo]:
    """Which idea a to-do is on. The page only knows the to-do's own id."""
    for view in await views(s, client):
        for candidate, todo in zip(todo_ids(view.slug, view.content.todos), view.content.todos):
            if candidate == todo_id:
                return view, todo
    raise not_found("Todo")


def _index(slug: str, todos: list[ParsedTodo], todo_id: int) -> int:
    try:
        return todo_ids(slug, todos).index(todo_id)
    except ValueError:
        raise not_found("Todo") from None


# ---- Shapes the API returns ----


def summary(view: View) -> IdeaSummary:
    logo = view.logo
    return IdeaSummary(
        id=view.tile.id,
        title=view.title,
        status=view.content.status or "idea",
        progress=view.content.progress or 0,
        color=view.tile.file.color or DEFAULT_COLOR,
        public=view.tile.file.public,
        # Versioned by content, so it can be cached for a year and still change.
        logo_url=f"/api/ideas/{view.tile.id}/logo?v={logo[1][:16]}" if logo else None,
        github_repo=view.repo,
        position=view.position,
    )


def out(s: Session, view: View, error: str | None = None) -> IdeaOut:
    s.seen[view.slug] = copy.deepcopy(view.content)
    home = view.linked
    return IdeaOut(
        **summary(view).model_dump(),
        notes=view.content.notes,
        site=view.content.site,
        site_public=view.content.site_public,
        todos=todos_out(s, view),
        git_synced_at=home.synced_at if home else None,
        git_sync_error=error or (home.error if home else None) or view.issues_error,
        git_file_missing=home is not None and home.file is None and home.error is None,
    )


# ---- Writing ----


def board_file(slug: str, file: ParsedIdeaFile) -> bytes:
    """One idea as the board repo keeps it."""
    if _is_reference(file):
        text = render_reference_file(
            repo=file.repo or "",
            rank=file.rank or "",
            color=file.color or DEFAULT_COLOR,
            public=file.public,
        )
    else:
        text = render_idea_file(
            title=file.title or slug,
            notes=file.notes,
            status=file.status or "idea",
            progress=file.progress or 0,
            todos=file.todos,
            color=file.color or DEFAULT_COLOR,
            rank=file.rank,
            repo=file.repo,
            public=file.public,
            site=file.site,
            site_public=file.site_public,
        )
    return text.encode()


async def _commit(
    s: Session,
    change: Callable[[Board], Changes],
    message: str,
    client: httpx.AsyncClient,
) -> Board:
    return await commit_board(
        _board_repo(s),
        s.board_branch,
        change,
        f"{message} ({NOTE})",
        token=s.token,
        login=s.login,
        client=client,
    )


async def _edit_tile(
    s: Session,
    slug: str,
    change: Callable[[ParsedIdeaFile], ParsedIdeaFile],
    message: str,
    client: httpx.AsyncClient,
    extra: Callable[[Board], Changes] | None = None,
) -> Board:
    def files(board: Board) -> Changes:
        tile = board.by_slug(slug)
        if tile is None:
            raise not_found()
        wanted = change(copy.deepcopy(tile.file))
        same = wanted == tile.file
        return {
            **({} if same else {idea_file_path(slug): board_file(slug, wanted)}),
            **(extra(board) if extra else {}),
        }

    return await _commit(s, files, message, client)


async def _edit_content(
    s: Session,
    view: View,
    change: Callable[[ParsedIdeaFile], ParsedIdeaFile],
    message: str,
    client: httpx.AsyncClient,
) -> View:
    """Change what the idea says, in whichever repository says it."""
    if view.linked is not None and view.linked.error:
        # Unreadable is not the same as absent. Writing to the board instead
        # would fork the idea the moment its repo came back.
        raise GitHubError(f"{view.repo} can't be read right now: {view.linked.error}")
    if view.tracked:
        await linked.edit(s.login, view.repo or "", change, message, token=s.token, client=client)
        return await _again(s, view.slug, client)

    def on_board(file: ParsedIdeaFile) -> ParsedIdeaFile:
        if _is_reference(file):
            # The first thing said about a waiting idea that was only a pointer.
            file = replace(file, title=view.title, status="idea", progress=0)
        return change(file)

    return await _again(
        s, view.slug, client, await _edit_tile(s, view.slug, on_board, message, client)
    )


def _one_line(text: str) -> str:
    return " ".join(text.split())


def apply_fields(
    file: ParsedIdeaFile, wanted: dict, base: ParsedIdeaFile | None
) -> ParsedIdeaFile:
    """Set the fields somebody actually changed.

    A field sent back exactly as it was shown is not an edit, so it doesn't undo
    what happened in the repo since. Notes that changed on both sides merge.
    """
    updates = {}
    for name in CONTENT_FIELDS:
        if name not in wanted:
            continue
        value = wanted[name]
        if value is None and name != "site":
            continue
        if name == "title":
            value = _one_line(value)
            if not value:
                continue
        if name == "notes":
            value = value.strip()
        if base is not None and value == getattr(base, name):
            continue
        if name == "notes" and base is not None:
            value = merge_notes(base.notes, value, file.notes)
        updates[name] = value
    result = replace(file, **updates)
    return result if result.site else replace(result, site_public=False)


async def create(s: Session, fields: dict, client: httpx.AsyncClient) -> View:
    repo = fields.get("github_repo")
    home = (
        await linked.read(s.login, repo, token=s.token, fresh=True, client=client)
        if repo
        else None
    )
    if home is not None and home.error:
        raise GitHubError(f"{repo} can't be read: {home.error}")
    made: dict[str, str] = {}

    def files(board: Board) -> Changes:
        slug = unique_slug(fields["title"], {t.slug for t in board.tiles})
        made["slug"] = slug
        ranks = [t.file.rank for t in board.tiles if t.file.rank]
        file = ParsedIdeaFile(
            color=fields.get("color") or DEFAULT_COLOR,
            rank=between(max(ranks) if ranks else None, None),
            repo=repo,
            public=bool(fields.get("public")),
        )
        if home is None or home.file is None:
            file = apply_fields(replace(file, status="idea", progress=0), fields, None)
        return {idea_file_path(slug): board_file(slug, file)}

    board = await _commit(s, files, f"Add idea: {_one_line(fields['title'])[:60]}", client)
    return await _again(s, made["slug"], client, board)


async def update(s: Session, idea_id: int, fields: dict, client: httpx.AsyncClient) -> View:
    view = await find(s, idea_id, client)
    base = s.seen.get(view.slug)
    if "github_repo" in fields and (fields["github_repo"] or "").lower() != (
        view.repo or ""
    ).lower():
        return await _relink(s, view, fields, base, client)

    on_tile = {
        k: fields[k] for k in ("color", "public") if fields.get(k) is not None
    }
    if any(k in fields for k in CONTENT_FIELDS):
        # When the board holds the idea this is all one commit.
        with_tile = {} if view.tracked else on_tile

        def change(file: ParsedIdeaFile) -> ParsedIdeaFile:
            return replace(apply_fields(file, fields, base), **with_tile)

        if view.tracked or apply_fields(view.content, fields, base) != view.content:
            view = await _edit_content(s, view, change, f"Update idea: {view.title}", client)
            on_tile = {} if with_tile else on_tile
    if on_tile:
        board = await _edit_tile(
            s, view.slug, lambda f: replace(f, **on_tile), f"Update tile: {view.title}", client
        )
        view = await _again(s, view.slug, client, board)
    return view


async def _logo_bytes(
    s: Session, view: View, client: httpx.AsyncClient
) -> tuple[bytes, str] | None:
    logo = view.logo
    if logo is None:
        return None
    path = view.linked.logo_path if logo[0] and view.linked else view.tile.logo_path
    content_type = content_type_for_path(path or "")
    if content_type is None:
        return None
    data = await read_blob(logo[0] or s.board_repo or "", logo[1], token=s.token, client=client)
    return data, content_type


def _logo_files(board: Board, slug: str, logo: tuple[bytes, str] | None) -> Changes:
    """The board's copy of a tile image: this one, or none."""
    files: dict[str, bytes | None] = {p: None for p in board.logo_paths(slug)}
    if logo is not None:
        files[logo_path(slug, logo_path_for(logo[1]))] = logo[0]
    return files


async def _relink(
    s: Session, view: View, fields: dict, base: ParsedIdeaFile | None, client: httpx.AsyncClient
) -> View:
    """Point an idea at a different repo, or at none.

    A repo that already has an IDEA.md is adopted as it is. Otherwise the board
    takes the idea in whole, artwork included, so leaving a repo never leaves
    the idea behind in it.
    """
    if view.linked is not None and view.linked.error:
        raise GitHubError(f"{view.repo} can't be read right now: {view.linked.error}")
    repo = fields["github_repo"] or None
    home = None
    if repo:
        home = await linked.read(s.login, repo, token=s.token, fresh=True, client=client)
        if home.error:
            raise GitHubError(f"{repo} can't be read: {home.error}")
    tile = {k: fields[k] for k in ("color", "public") if fields.get(k) is not None}
    adopted = home is not None and home.file is not None
    keep = replace(
        apply_fields(view.content, fields, base),
        # An issue number means nothing outside the repo it was opened in.
        todos=[
            ParsedTodo(t.text, t.done) if view.repo else t for t in view.content.todos
        ],
    )
    logo = None if adopted else await _logo_bytes(s, view, client)

    def change(file: ParsedIdeaFile) -> ParsedIdeaFile:
        keys = {"color": file.color, "rank": file.rank, "public": file.public, **tile}
        if adopted:
            return ParsedIdeaFile(repo=repo, **keys)
        return replace(
            keep,
            title=keep.title or view.title,
            status=keep.status or "idea",
            progress=keep.progress or 0,
            repo=repo,
            **keys,
        )

    board = await _edit_tile(
        s,
        view.slug,
        change,
        f"Link {view.title} to {repo}" if repo else f"Unlink {view.title}",
        client,
        lambda b: _logo_files(b, view.slug, logo),
    )
    s.seen.pop(view.slug, None)
    return await _again(s, view.slug, client, board)


async def start_tracking(s: Session, view: View, client: httpx.AsyncClient) -> View:
    """Add IDEA.md to a waiting idea's repo, which then becomes its home."""
    repo = view.repo or ""
    if not view.tracked:
        content = replace(view.content, title=view.title)
        await linked.create(s.login, repo, content, token=s.token, client=client)
    if view.tile.logo_sha and not (view.linked and view.linked.logo_sha):
        logo = await _logo_bytes(s, view, client)
        if logo is not None:
            await linked.put_logo(s.login, repo, *logo, token=s.token, client=client)
    # Last, so a failure above leaves the board still holding the idea.
    board = await _edit_tile(
        s,
        view.slug,
        lambda f: ParsedIdeaFile(repo=f.repo, rank=f.rank, color=f.color, public=f.public),
        f"Keep {view.title} in {repo}",
        client,
        lambda b: _logo_files(b, view.slug, None),
    )
    return await _again(s, view.slug, client, board)


async def give_repo(
    s: Session,
    idea_id: int,
    name: str,
    org: str | None,
    private: bool,
    client: httpx.AsyncClient,
) -> tuple[View, str | None]:
    """Create a repo for a held idea and move the idea into it."""
    view = await find(s, idea_id, client)
    if view.repo:
        raise bad_request(f"This idea already lives in {view.repo}")
    full_name, _branch = await create_repo(
        name, org=org, private=private, description=view.title, token=s.token, client=client
    )
    # The pointer goes down first: if seeding then fails, the idea is waiting
    # with everything it had, and the page offers to try again.
    board = await _edit_tile(
        s,
        view.slug,
        lambda f: replace(f, repo=full_name, status=f.status or "idea"),
        f"Link {view.title} to {full_name}",
        client,
    )
    view = await _again(s, view.slug, client, board)
    try:
        return await start_tracking(s, view, client), None
    except GitHubError as exc:
        return await _again(s, view.slug, client), str(exc)


async def delete(s: Session, idea_id: int, client: httpx.AsyncClient) -> None:
    """Take an idea off the board. A repo of its own is left alone."""
    view = await find(s, idea_id, client, fresh=False)
    prefix = idea_file_path(view.slug).rsplit("/", 1)[0] + "/"
    await _commit(
        s,
        lambda board: {p: None for p in board.tree if p.startswith(prefix)},
        f"Remove idea: {view.title}",
        client,
    )
    s.seen.pop(view.slug, None)


async def reorder(s: Session, positions: dict[int, int], client: httpx.AsyncClient) -> None:
    def files(board: Board) -> Changes:
        order = sorted(
            enumerate(board.tiles), key=lambda at: (positions.get(at[1].id, at[0]), at[0])
        )
        tiles = [tile for _, tile in order]
        # Repair rewrites as few ranks as it can: one drag is one file.
        return {
            idea_file_path(t.slug): board_file(t.slug, replace(t.file, rank=rank))
            for t, rank in zip(tiles, repair([t.file.rank for t in tiles]))
            if rank != t.file.rank
        }

    await _commit(s, files, "Reorder board", client)


# ---- Logos ----


async def set_logo(
    s: Session, idea_id: int, logo: tuple[bytes, str] | None, client: httpx.AsyncClient
) -> View:
    view = await find(s, idea_id, client)
    if view.linked is not None and view.linked.error:
        raise GitHubError(f"{view.repo} can't be read right now: {view.linked.error}")
    if view.tracked:
        repo = view.repo or ""
        if logo is None:
            await linked.delete_logo(s.login, repo, token=s.token, client=client)
        else:
            await linked.put_logo(s.login, repo, *logo, token=s.token, client=client)
        if not view.tile.logo_sha:
            return await _again(s, view.slug, client)
        logo = None  # and drop the board's stale copy, which would show through
    board = await _commit(
        s,
        lambda b: _logo_files(b, view.slug, logo),
        f"{'Update' if logo else 'Remove'} logo: {view.title}",
        client,
    )
    return await _again(s, view.slug, client, board)


async def read_logo(
    s: Session, idea_id: int, client: httpx.AsyncClient
) -> tuple[bytes, str]:
    found = await _logo_bytes(s, await find(s, idea_id, client, fresh=False), client)
    if found is None:
        raise not_found("Logo")
    return found


# ---- To-do operations ----


def _written(s: Session, view: View, key: ParsedTodo) -> TodoOut:
    """The to-do as it now stands, found by what it is rather than its old id."""
    todos = todos_out(s, view)
    matches = [
        out_
        for out_, raw in zip(todos, view.content.todos)
        if (raw.issue == key.issue if key.issue else raw.text == key.text)
    ]
    if not matches:
        raise not_found("Todo")
    return matches[0]


async def add_todo(s: Session, idea_id: int, text: str, client: httpx.AsyncClient) -> TodoOut:
    view = await find(s, idea_id, client)
    todo = ParsedTodo(_one_line(text), False)
    if not todo.text:
        raise bad_request("A to-do needs some text")
    view = await _edit_content(
        s,
        view,
        lambda f: replace(f, todos=[*f.todos, todo]),
        f"Add todo: {todo.text[:50]}",
        client,
    )
    return todos_out(s, view)[-1]


async def update_todo(
    s: Session, todo_id: int, fields: dict, client: httpx.AsyncClient
) -> tuple[View, TodoOut]:
    view, todo = await find_todo(s, todo_id, client)
    text = _one_line(fields["text"]) if fields.get("text") else None
    done, position = fields.get("done"), fields.get("position")
    if todo.issue and view.repo and (text is not None or done is not None):
        # The issue owns both, so it changes first and the file follows.
        issue = await update_issue(
            view.repo,
            todo.issue,
            title=text,
            state=None if done is None else ("closed" if done else "open"),
            token=s.token,
            client=client,
        )
        linked.remember_issue(s.login, view.repo, issue)
    made: dict[str, int] = {}

    def change(file: ParsedIdeaFile) -> ParsedIdeaFile:
        todos = list(file.todos)
        at = _index(view.slug, todos, todo_id)
        item = todos.pop(at)
        item = ParsedTodo(
            text if text is not None else item.text,
            done if done is not None else item.done,
            item.issue,
        )
        at = at if position is None else max(0, min(position, len(todos)))
        todos.insert(at, item)
        made["at"] = at
        return replace(file, todos=todos)

    view = await _edit_content(s, view, change, f"Update todo: {(text or todo.text)[:50]}", client)
    return view, todos_out(s, view)[made["at"]]


async def delete_todo(s: Session, todo_id: int, client: httpx.AsyncClient) -> View:
    """Drop a to-do. An issue behind it stays open: tidying a tile isn't closing work."""
    view, todo = await find_todo(s, todo_id, client)

    def change(file: ParsedIdeaFile) -> ParsedIdeaFile:
        todos = list(file.todos)
        del todos[_index(view.slug, todos, todo_id)]
        return replace(file, todos=todos)

    return await _edit_content(s, view, change, f"Remove todo: {todo.text[:50]}", client)


async def promote_todo(
    s: Session, todo_id: int, client: httpx.AsyncClient
) -> tuple[View, TodoOut]:
    """Open an issue for a to-do and bind the two together."""
    view, todo = await find_todo(s, todo_id, client)
    if not view.repo:
        raise bad_request("Idea has no linked GitHub repo")
    if todo.issue:
        return view, _written(s, view, todo)
    issue = await create_issue(
        view.repo,
        todo.text,
        f"Tracked on the IdeaBRD board under **{view.title}**.",
        token=s.token,
        client=client,
    )
    linked.remember_issue(s.login, view.repo, issue)

    def change(file: ParsedIdeaFile) -> ParsedIdeaFile:
        todos = list(file.todos)
        at = _index(view.slug, todos, todo_id)
        todos[at] = todos[at]._replace(issue=issue.number)
        return replace(file, todos=todos)

    view = await _edit_content(s, view, change, f"Link todo to issue #{issue.number}", client)
    return view, _written(s, view, todo._replace(issue=issue.number))


async def import_issues(
    s: Session, idea_id: int, state: str, client: httpx.AsyncClient
) -> tuple[View, int]:
    """Adopt the repo's issues as to-dos, skipping those already here."""
    view = await find(s, idea_id, client)
    if not view.repo:
        raise bad_request("Idea has no linked GitHub repo")
    issues = await linked.issues_for(
        s.login, view.repo, token=s.token, fresh=True, client=client
    )
    wanted = [i for _, i in sorted(issues.items()) if state in ("all", i.state)]
    added = {"count": 0}

    def change(file: ParsedIdeaFile) -> ParsedIdeaFile:
        known = {t.issue for t in file.todos}
        new = [
            ParsedTodo(_one_line(i.title), i.state == "closed", i.number)
            for i in wanted
            if i.number not in known and i.title.strip()
        ]
        added["count"] = len(new)
        return replace(file, todos=[*file.todos, *new])

    if wanted:
        view = await _edit_content(s, view, change, "Import issues as to-dos", client)
    return view, added["count"]

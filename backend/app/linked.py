"""An idea's own repository: its IDEA.md, its logo and the issues behind it.

The board records where an idea lives; this reads and writes the idea there.
Git is the only copy, so there is nothing to sync, only something to read
again. Three rules carry over from when there was:

**No file appears unasked.** A repo without an IDEA.md is reported as having
none. Creating it is somebody's explicit yes (see ``app.ideas.start_tracking``).

**An edit is made to the file as it is now.** ``edit`` takes a function from
the parsed file to the parsed file. If the file changed on GitHub meanwhile the
write is refused, and the function runs again on the newer file, so an edit
made there is built on rather than overwritten.

**An issue owns its to-do.** For an item written "Build MVP (#12)", the issue's
title and state win over whatever the checkbox in the file says.
"""

from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from app.boardrepo import IDEA_FILE
from app.github import (
    GitHubError,
    Issue,
    delete_file,
    list_dir,
    list_issues,
    put_file,
)
from app.ideafile import ParsedIdeaFile, parse_idea_file, render_idea_file
from app.logos import LOGO_NAMES, MAX_LOGO_BYTES, logo_path_for
from app.store import (
    is_superseded,
    lock_for,
    read_blob,
    reinstate,
    remember_blob,
    supersede,
)

NOTE = "via IdeaBRD"

# How long a tile on the board is trusted without looking. Opening an idea
# always looks, and a webhook makes the next look immediate, so this only bounds
# how stale a tile gets when neither happens.
TTL_SECONDS = 600.0
ISSUES_TTL_SECONDS = 60.0


@dataclass
class Linked:
    """What an idea's own repository held when it was last read."""

    repo: str
    file: ParsedIdeaFile | None = None  # None: there is no IDEA.md
    sha: str | None = None
    logo_path: str | None = None
    logo_sha: str | None = None
    read_at: float = 0.0
    synced_at: datetime | None = None
    # Why the last attempt to read failed. The rest is then the last known good.
    error: str | None = None


# Keyed by login: a private repo read with one person's token must never be
# answered from cache to another's.
_linked: dict[tuple[str, str], Linked] = {}
_issues: dict[tuple[str, str], tuple[float, dict[int, Issue]]] = {}


def clear_cache() -> None:
    _linked.clear()
    _issues.clear()


def _key(login: str, repo: str) -> tuple[str, str]:
    return login.lower(), repo.lower()


def known(login: str, repo: str) -> Linked | None:
    """What was last read, without asking GitHub."""
    return _linked.get(_key(login, repo))


async def read(
    login: str,
    repo: str,
    *,
    token: str,
    fresh: bool = False,
    client: httpx.AsyncClient | None = None,
) -> Linked:
    """The repo's IDEA.md and logo. Never raises: a failure is on ``error``.

    One listing says whether either file moved, and what hasn't is not fetched.
    """
    key = _key(login, repo)
    known = _linked.get(key)
    if (
        known is not None
        and not fresh
        and known.error is None
        and time.monotonic() - known.read_at < TTL_SECONDS
    ):
        return known
    try:
        listing = await list_dir(repo, token=token, client=client)
        found = Linked(repo=repo)
        entry = listing.get(IDEA_FILE)
        if known is not None and (
            (entry is None and known.sha and is_superseded(repo, IDEA_FILE, "absent"))
            or (entry is not None and is_superseded(repo, IDEA_FILE, entry[0]))
        ):
            # GitHub is still listing what we just replaced.
            found.file, found.sha = known.file, known.sha
        elif entry is not None:
            found.sha = entry[0]
            if known is not None and known.sha == entry[0]:
                found.file = known.file
            else:
                raw = await read_blob(repo, entry[0], token=token, client=client)
                found.file = parse_idea_file(raw.decode("utf-8", "replace"))
        for name in LOGO_NAMES:
            logo = listing.get(name)
            if logo is not None and logo[1] <= MAX_LOGO_BYTES:
                found.logo_path, found.logo_sha = name, logo[0]
                break
        if known is not None and is_superseded(
            repo, "logo", found.logo_sha or "absent"
        ):
            found.logo_path, found.logo_sha = known.logo_path, known.logo_sha
    except GitHubError as exc:
        stale = copy.copy(known) if known is not None else Linked(repo=repo)
        stale.error = str(exc)
        _linked[key] = stale
        return stale
    found.read_at = time.monotonic()
    found.synced_at = datetime.now(timezone.utc)
    _linked[key] = found
    return found


def _wrote_file(login: str, repo: str, text: str, sha: str, before: str | None) -> Linked:
    known = _linked.setdefault(_key(login, repo), Linked(repo=repo))
    supersede(repo, IDEA_FILE, before or "absent")
    reinstate(repo, IDEA_FILE, sha)
    remember_blob(repo, text.encode())
    updated = copy.copy(known)
    updated.file, updated.sha, updated.error = parse_idea_file(text), sha, None
    updated.read_at = time.monotonic()
    updated.synced_at = datetime.now(timezone.utc)
    _linked[_key(login, repo)] = updated
    return updated


def render(content: ParsedIdeaFile, fallback_title: str) -> str:
    """A linked repo's IDEA.md: the idea, and none of anyone's board keys."""
    return render_idea_file(
        title=content.title or fallback_title,
        notes=content.notes,
        status=content.status or "idea",
        progress=content.progress or 0,
        todos=content.todos,
        site=content.site,
        site_public=content.site_public,
    )


async def edit(
    login: str,
    repo: str,
    change: Callable[[ParsedIdeaFile], ParsedIdeaFile],
    message: str,
    *,
    token: str,
    client: httpx.AsyncClient | None = None,
) -> Linked:
    """Commit ``change`` applied to the repo's current IDEA.md."""
    async with lock_for(repo):
        for attempt in range(4):
            now = await read(login, repo, token=token, fresh=True, client=client)
            if now.error:
                raise GitHubError(now.error)
            if now.file is None:
                raise GitHubError(f"{repo} no longer has an IDEA.md", status_code=409)
            wanted = change(copy.deepcopy(now.file))
            if wanted == now.file:
                return now  # don't reformat a hand-written file to say nothing
            text = render(wanted, repo.split("/")[-1])
            try:
                sha = await put_file(
                    repo,
                    IDEA_FILE,
                    text,
                    f"{message} ({NOTE})",
                    sha=now.sha,
                    token=token,
                    client=client,
                )
            except GitHubError as exc:
                if exc.status_code != 409 or attempt == 3:
                    raise
                await asyncio.sleep(0.4 * (attempt + 1))
                continue
            return _wrote_file(login, repo, text, sha, now.sha)
    raise AssertionError("unreachable")  # pragma: no cover


async def create(
    login: str,
    repo: str,
    content: ParsedIdeaFile,
    *,
    token: str,
    client: httpx.AsyncClient | None = None,
) -> Linked:
    """Write the first IDEA.md. A file somebody added meanwhile is left alone.

    No sha is sent, which GitHub only accepts when the path does not exist.
    """
    async with lock_for(repo):
        text = render(content, repo.split("/")[-1])
        sha = await put_file(
            repo,
            IDEA_FILE,
            text,
            f"Track idea in {IDEA_FILE} ({NOTE})",
            token=token,
            client=client,
        )
        return _wrote_file(login, repo, text, sha, None)


async def put_logo(
    login: str,
    repo: str,
    data: bytes,
    content_type: str,
    *,
    token: str,
    client: httpx.AsyncClient | None = None,
) -> None:
    """Commit the tile image as idea_logo.<ext>, leaving exactly that one."""
    path = logo_path_for(content_type)
    async with lock_for(repo):
        for attempt in range(3):
            listing = await list_dir(repo, token=token, client=client)
            try:
                sha = await put_file(
                    repo,
                    path,
                    data,
                    f"Update idea logo ({NOTE})",
                    sha=listing[path][0] if path in listing else None,
                    token=token,
                    client=client,
                )
                break
            except GitHubError as exc:
                if exc.status_code != 409 or attempt == 2:
                    raise
                await asyncio.sleep(0.4 * (attempt + 1))
        before = _linked.get(_key(login, repo))
        for name in LOGO_NAMES:
            if name != path and name in listing:
                await delete_file(
                    repo,
                    name,
                    f"Remove replaced idea logo ({NOTE})",
                    sha=listing[name][0],
                    token=token,
                    client=client,
                )
        _wrote_logo(login, repo, path, sha, before)
        remember_blob(repo, data)


async def delete_logo(
    login: str, repo: str, *, token: str, client: httpx.AsyncClient | None = None
) -> None:
    async with lock_for(repo):
        listing = await list_dir(repo, token=token, client=client)
        before = _linked.get(_key(login, repo))
        for name in LOGO_NAMES:
            if name in listing:
                await delete_file(
                    repo,
                    name,
                    f"Remove idea logo ({NOTE})",
                    sha=listing[name][0],
                    token=token,
                    client=client,
                )
        _wrote_logo(login, repo, None, None, before)


def _wrote_logo(
    login: str, repo: str, path: str | None, sha: str | None, before: Linked | None
) -> None:
    supersede(repo, "logo", (before.logo_sha if before else None) or "absent")
    reinstate(repo, "logo", sha or "absent")
    updated = copy.copy(before) if before is not None else Linked(repo=repo)
    updated.logo_path, updated.logo_sha = path, sha
    _linked[_key(login, repo)] = updated


# ---- Issues ----


async def issues_for(
    login: str,
    repo: str,
    *,
    token: str,
    fresh: bool = False,
    client: httpx.AsyncClient | None = None,
) -> dict[int, Issue]:
    key = _key(login, repo)
    known = _issues.get(key)
    if known is not None and not fresh and time.monotonic() - known[0] < ISSUES_TTL_SECONDS:
        return known[1]
    found = await list_issues(repo, token=token, client=client)
    _issues[key] = (time.monotonic(), found)
    return found


def known_issues(login: str, repo: str) -> dict[int, Issue]:
    known = _issues.get(_key(login, repo))
    return known[1] if known else {}


def remember_issue(login: str, repo: str, issue: Issue) -> None:
    """Take one issue's word for itself, without listing the rest again.

    Also restarts the clock: GitHub's list can lag a change it just announced.
    """
    _issues[_key(login, repo)] = (
        time.monotonic(),
        {**known_issues(login, repo), issue.number: issue},
    )


def forget_issue(login: str, repo: str, number: int) -> None:
    kept = {n: i for n, i in known_issues(login, repo).items() if n != number}
    _issues[_key(login, repo)] = (time.monotonic(), kept)

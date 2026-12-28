"""The board, read from and written to its git repository.

There is no database and no second copy of an idea: the
repo is the board, the same way it already is for the Android app, and this
module is the server's half of that — the equivalent of the app's `BoardStore`,
speaking to GitHub's API rather than to a checkout, because a server that keeps
no clone keeps nothing to lose or to back up.

Two things are worth understanding before reading further.

**Ideas are slugs; the API is integers.** Git has no autoincrement, and giving
it one would mean a manifest — the one file every writer is guaranteed to
conflict on. So an idea's id is hashed from its slug, by the same FNV-1a the
Android app and the browser build already use, which means the three agree on
what `/api/ideas/12345` refers to without ever having spoken.

**Reads are cached against the commit.** Listing a board is one tree request
plus a blob per idea, which is far too much to repeat on every poll. The cache
is keyed on the branch's head, so it is exactly as stale as the repo is old:
one cheap request confirms the head, and everything else is served from memory
until somebody commits.

**A write is a change to the board as it is now.** ``commit_board`` takes a
function from the current board to the files that should differ, builds one
commit from it, and moves the branch without force. If somebody else moved the
branch first, the function runs again on the board they left, so their commit
is kept and ours lands on top of it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections import OrderedDict, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import httpx

from app.boardrepo import (
    FORMAT_VERSION,
    IDEAS_DIR,
    MARKER_FILE,
    README_FILE,
    README_SENTINEL,
    github_stub_readmes,
    idea_file_path,
    render_readme,
)
from app.config import settings
from app.github import (
    FILE_MODE,
    GitHubError,
    create_blob,
    create_commit,
    create_tree,
    get_blob,
    get_ref,
    get_tree,
    update_ref,
)
from app.ideafile import ParsedIdeaFile, parse_idea_file
from app.logos import LOGO_NAMES

DEFAULT_BRANCH = "main"

# FNV-1a, 32-bit, folded to 31 so the result is a positive integer everywhere.
_FNV_OFFSET = 0x811C9DC5
_FNV_PRIME = 0x01000193
_MASK32 = 0xFFFFFFFF


def id_for(slug: str) -> int:
    """A stable positive id for a slug.

    Deliberately the same arithmetic as `idFor` in the browser build: the id
    goes in URLs, so a board opened on a phone and the same board opened in a
    browser have to arrive at the same number for the same idea.
    """
    hashed = _FNV_OFFSET
    for char in slug:
        hashed = (hashed ^ ord(char)) & _MASK32
        hashed = (hashed * _FNV_PRIME) & _MASK32
    return (hashed >> 1) or 1


@dataclass
class Tile:
    """One idea as the repository has it."""

    slug: str
    file: ParsedIdeaFile
    logo_path: str | None = None
    logo_sha: str | None = None

    @property
    def id(self) -> int:
        return id_for(self.slug)


@dataclass
class Board:
    """A board at one commit."""

    repo: str
    branch: str
    commit: str | None
    tiles: list[Tile] = field(default_factory=list)
    # Every file in the repo, path -> blob sha, not only the board's own.
    tree: dict[str, str] = field(default_factory=dict)

    def by_slug(self, slug: str) -> Tile | None:
        return next((t for t in self.tiles if t.slug == slug), None)

    def by_id(self, idea_id: int) -> Tile | None:
        return next((t for t in self.tiles if t.id == idea_id), None)

    def logo_paths(self, slug: str) -> list[str]:
        prefix = f"{IDEAS_DIR}/{slug}/idea_logo."
        return [p for p in self.tree if p.startswith(prefix)]


def new_client() -> httpx.AsyncClient:
    """One connection pool for the several requests a page is made of."""
    return httpx.AsyncClient(base_url=settings.github_api_base, timeout=20.0)


# (repo, branch) -> the board at its newest commit seen. Only ever served after
# a ref lookup with the caller's own token, which is what decides who may read.
_cache: dict[tuple[str, str], Board] = {}
_CACHE_LIMIT = 64

# (repo, blob sha) -> content. Content-addressed, so it cannot go stale; the
# shas come from a listing the caller's token was allowed to read.
_blobs: OrderedDict[tuple[str, str], bytes] = OrderedDict()
_blob_bytes = 0
_BLOB_LIMIT = 48 * 1024 * 1024

# GitHub is not always read-your-writes consistent: a ref read just after it
# moved can still name the old commit. Shas we ourselves replaced are ignored
# for a moment, so an edit doesn't appear to undo itself.
_SUPERSEDED_SECONDS = 30.0
_superseded: dict[tuple[str, str, str], float] = {}

_locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


def lock_for(repo: str) -> asyncio.Lock:
    """Our own writes to one repo queue up instead of racing each other."""
    return _locks[repo.lower()]


def supersede(repo: str, what: str, sha: str | None) -> None:
    """Record that we just replaced ``sha`` (a commit or a blob) in ``repo``."""
    now = time.monotonic()
    for key in [k for k, at in _superseded.items() if now - at > _SUPERSEDED_SECONDS]:
        del _superseded[key]
    if sha:
        _superseded[(repo.lower(), what, sha)] = now


def reinstate(repo: str, what: str, sha: str) -> None:
    """``sha`` is current again, so an edit that restored it is not ignored."""
    _superseded.pop((repo.lower(), what, sha), None)


def is_superseded(repo: str, what: str, sha: str) -> bool:
    at = _superseded.get((repo.lower(), what, sha))
    return at is not None and time.monotonic() - at < _SUPERSEDED_SECONDS


def clear_cache() -> None:
    """Forget everything. For tests."""
    global _blob_bytes
    _cache.clear()
    _blobs.clear()
    _superseded.clear()
    _locks.clear()
    _blob_bytes = 0


def blob_sha(data: bytes) -> str:
    """Git's own hash for a file's contents, so unchanged files are never sent."""
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def remember_blob(repo: str, data: bytes) -> str:
    global _blob_bytes
    sha = blob_sha(data)
    key = (repo.lower(), sha)
    if key not in _blobs:
        _blobs[key] = data
        _blob_bytes += len(data)
        while _blob_bytes > _BLOB_LIMIT and len(_blobs) > 1:
            _, dropped = _blobs.popitem(last=False)
            _blob_bytes -= len(dropped)
    return sha


async def read_blob(
    repo: str,
    sha: str,
    *,
    token: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> bytes:
    key = (repo.lower(), sha)
    if key in _blobs:
        _blobs.move_to_end(key)
        return _blobs[key]
    data = await get_blob(repo, sha, token=token, client=client)
    remember_blob(repo, data)
    return data


def _slug_of(path: str) -> str | None:
    """`ideas/<slug>/IDEA.md` -> `<slug>`, and nothing else."""
    parts = path.split("/")
    if len(parts) == 3 and parts[0] == IDEAS_DIR and parts[2] == "IDEA.md":
        return parts[1]
    return None


async def _assemble(
    repo: str,
    branch: str,
    commit: str,
    tree: dict[str, str],
    *,
    token: str | None,
    client: httpx.AsyncClient | None,
) -> Board:
    """Build the board a tree describes, and make it the one we remember."""
    board = Board(repo=repo, branch=branch, commit=commit, tree=tree)
    slugs = {path: slug for path in tree if (slug := _slug_of(path))}
    contents = await asyncio.gather(
        *(read_blob(repo, tree[path], token=token, client=client) for path in slugs)
    )
    for (_path, slug), raw in zip(slugs.items(), contents):
        # Same preference order everywhere a directory holds two logos, and no
        # SVG: it is a document that can carry script.
        logo = next(
            (p for name in LOGO_NAMES if (p := f"{IDEAS_DIR}/{slug}/{name}") in tree),
            None,
        )
        board.tiles.append(
            Tile(
                slug=slug,
                file=parse_idea_file(raw.decode("utf-8", "replace")),
                logo_path=logo,
                logo_sha=tree[logo] if logo else None,
            )
        )
    board.tiles.sort(key=lambda t: (t.file.rank or "", t.slug))
    key = (repo.lower(), branch)
    if key not in _cache and len(_cache) >= _CACHE_LIMIT:
        _cache.pop(next(iter(_cache)))
    _cache[key] = board
    return board


async def read_board(
    repo: str,
    branch: str = DEFAULT_BRANCH,
    *,
    token: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> Board:
    """Every idea on the board, at the branch's current head."""
    head = await get_ref(repo, branch, token=token, client=client)
    if head is None:
        # A repo with no commits is a board with no ideas, not an error: it is
        # what a board looks like in the moment after it is created.
        return Board(repo=repo, branch=branch, commit=None)

    cached = _cache.get((repo.lower(), branch))
    if cached is not None and (
        cached.commit == head or is_superseded(repo, "head", head)
    ):
        return cached

    tree = await get_tree(repo, head, token=token, client=client)
    if not tree:
        # A commit that exists but lists nothing is GitHub not having caught
        # up. Believing it would show, and then remember, an empty board.
        raise GitHubError("GitHub returned an empty board; try again in a moment")
    return await _assemble(repo, branch, head, tree, token=token, client=client)


def cached_board(repo: str, branch: str = DEFAULT_BRANCH) -> Board | None:
    """The board as last read, without asking GitHub."""
    return _cache.get((repo.lower(), branch))


async def read_idea(
    repo: str,
    slug: str,
    branch: str = DEFAULT_BRANCH,
    *,
    token: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> Tile | None:
    """One idea, without reading the rest of the board."""
    board = await read_board(repo, branch, token=token, client=client)
    return board.by_slug(slug)


# ---- Writing ----


def marker_content() -> bytes:
    """The ``.ideabrd`` file, which is both a version and a claim on the layout."""
    return (
        json.dumps(
            {
                "version": FORMAT_VERSION,
                "layout": f"{IDEAS_DIR}/<slug>/IDEA.md",
                "generator": "IdeaBRD",
            },
            indent=2,
        )
        + "\n"
    ).encode()


def _managed(path: str) -> bool:
    """Whether a path belongs to the board, and so may be written or removed."""
    return path == MARKER_FILE or path.startswith(f"{IDEAS_DIR}/")


async def _readme_is_ours(
    board: Board, desired: bytes, *, token: str | None, client: httpx.AsyncClient | None
) -> bool:
    """Whether the repo's README may be rewritten.

    Ours to write when there is none, when it carries our sentinel, or when it
    is still the stub GitHub left on creation. Anything else is someone's own.
    """
    sha = board.tree.get(README_FILE)
    if sha is None or sha == blob_sha(desired):
        return True
    existing = await read_blob(board.repo, sha, token=token, client=client)
    return existing in github_stub_readmes(board.repo) or (
        README_SENTINEL.encode() in existing
    )


# What a change wants different: path -> new bytes, or None to remove it.
Changes = Mapping[str, bytes | None]
_ATTEMPTS = 4


async def commit_board(
    repo: str,
    branch: str,
    change: Callable[[Board], Changes],
    message: str,
    *,
    token: str,
    login: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> Board:
    """Apply ``change`` to the board as one commit, and return the new board.

    ``change`` must be a pure function of the board it is given: it runs again
    on the newer board whenever somebody else's commit got there first. Files
    already as wanted are not written, and wanting nothing makes no commit.
    """
    async with lock_for(repo):
        for attempt in range(_ATTEMPTS):
            board = await read_board(repo, branch, token=token, client=client)
            if board.commit is None:
                raise GitHubError(
                    f"{repo} has no commits on {branch!r} yet. Make one there first.",
                    status_code=409,
                )
            wanted = dict(change(board))
            stray = [p for p in wanted if not _managed(p)]
            if stray:  # a bug, and one that would touch somebody's own files
                raise ValueError(f"Not a board path: {stray[0]}")
            writes = {
                p: d
                for p, d in wanted.items()
                if d is not None and board.tree.get(p) != blob_sha(d)
            }
            removals = [p for p, d in wanted.items() if d is None and p in board.tree]
            if not writes and not removals:
                return board
            readme = render_readme(login, repo)
            if board.tree.get(README_FILE) != blob_sha(readme) and await _readme_is_ours(
                board, readme, token=token, client=client
            ):
                writes[README_FILE] = readme
            try:
                entries: list[dict] = [
                    {
                        "path": path,
                        "mode": FILE_MODE,
                        "type": "blob",
                        "sha": await create_blob(repo, data, token=token, client=client),
                    }
                    for path, data in sorted(writes.items())
                ]
                entries += [
                    {"path": path, "mode": FILE_MODE, "type": "blob", "sha": None}
                    for path in removals
                ]
                tree_sha = await create_tree(
                    repo, entries, base_tree=board.commit, token=token, client=client
                )
                commit = await create_commit(
                    repo, message, tree_sha, [board.commit], token=token, client=client
                )
                # Never forced: a refusal means somebody else moved the branch.
                await update_ref(repo, branch, commit, token=token, client=client)
            except GitHubError as exc:
                if exc.status_code != 409 or attempt == _ATTEMPTS - 1:
                    raise
                await asyncio.sleep(0.4 * (attempt + 1))
                continue

            supersede(repo, "head", board.commit)
            # Built from what was just written rather than read back, since a
            # read this soon may still see the board as it was.
            tree = {p: s for p, s in board.tree.items() if p not in removals}
            for path, data in writes.items():
                tree[path] = remember_blob(repo, data)
            return await _assemble(
                repo, branch, commit, tree, token=token, client=client
            )
    raise AssertionError("unreachable")  # pragma: no cover


def idea_path(slug: str) -> str:
    """Where an idea's file lives, for callers that write one."""
    return idea_file_path(slug)

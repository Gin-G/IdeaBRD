"""Which repo is the board, and what the app may do to it."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from app import sessions, store
from app.boardrepo import MARKER_FILE, README_FILE, README_SENTINEL
from app.config import settings
from app.github import GitHubError
from app.sessions import Session
from app.store import blob_sha, commit_board, id_for, read_board
from tests.conftest import BOARD, client_for
from tests.test_ideas import add


@pytest.fixture
async def boardless(gh):
    async with client_for(Session(login="octocat", token="tok")) as c:
        yield c


async def test_a_new_board_is_made_and_ready(boardless, gh):
    assert (await boardless.get("/api/board")).json()["board_repo"] is None
    r = await boardless.post("/api/board/init", json={"name": "b", "org": "acme"})
    assert r.json()["board_repo"] == "acme/b"
    repo = gh.repos["acme/b"]
    assert repo.private and MARKER_FILE in repo.files
    assert README_SENTINEL in repo.text(README_FILE)  # GitHub's stub made way
    await add(boardless, "First")
    assert "ideas/first/IDEA.md" in repo.files


async def test_a_taken_name_leaves_things_as_they_were(boardless, gh):
    gh.add("octocat/b")
    assert (await boardless.post("/api/board/init", json={"name": "b"})).status_code == 422
    assert (await boardless.get("/api/board")).json()["board_repo"] is None


async def test_somebodys_project_is_not_made_a_board_unasked(boardless, gh):
    repo = gh.add("octocat/project", {"src/main.py": "x", "README.md": "mine"})
    r = await boardless.put("/api/board", json={"board_repo": "octocat/project"})
    assert r.status_code == 409 and not repo.messages
    r = await boardless.put("/api/board", json={"board_repo": "octocat/project", "opt_in": True})
    assert r.json()["board_repo"] == "octocat/project"
    # And even then a README somebody wrote is theirs.
    assert repo.text("README.md") == "mine" and repo.text("src/main.py") == "x"


async def test_an_existing_board_is_used_as_it_is(boardless, board, gh):
    board.branch = "trunk"
    r = await boardless.put("/api/board", json={"board_repo": BOARD})
    assert r.json()["board_branch"] == "trunk" and not board.messages
    r = await boardless.put("/api/board", json={"board_repo": None})
    assert r.json()["board_repo"] is None and MARKER_FILE in board.files


async def test_a_repo_that_is_not_there(boardless):
    r = await boardless.put("/api/board", json={"board_repo": "octocat/nope"})
    assert r.status_code == 404


async def test_owners(boardless, gh):
    r = (await boardless.get("/api/board/owners")).json()
    assert r["owners"] == [{"login": "octocat", "kind": "user"}, {"login": "acme", "kind": "org"}]
    gh.scopes = "repo"
    r = (await boardless.get("/api/board/owners")).json()
    assert len(r["owners"]) == 1 and r["orgs_visible"] is False


# ---- finding it again ----


@asynccontextmanager
async def dev_sign_in(gh, monkeypatch, **cookie):
    monkeypatch.setattr(settings, "dev_login", True)
    monkeypatch.setattr(settings, "github_token", "tok")
    async with client_for(**cookie) as c:
        assert (await c.get("/api/auth/login")).status_code == 307
        yield c


async def test_the_board_with_the_usual_name_is_found_at_sign_in(gh, board, monkeypatch):
    async with dev_sign_in(gh, monkeypatch) as c:
        assert (await c.get("/api/board")).json()["board_repo"] == BOARD


async def test_the_last_choice_outlives_a_restart(gh, board, monkeypatch):
    gh.add("octocat/other", {MARKER_FILE: "{}"})
    async with dev_sign_in(gh, monkeypatch) as c:
        await c.put("/api/board", json={"board_repo": "octocat/other"})
        sessions.clear()
        assert (await c.get("/api/board")).status_code == 401
        await c.get("/api/auth/login")
        assert (await c.get("/api/board")).json()["board_repo"] == "octocat/other"


async def test_a_board_remembered_for_somebody_else_is_not_used(gh, board, monkeypatch):
    gh.add("octocat/other", {MARKER_FILE: "{}"})
    cookie = {"board": {"login": "mallory", "repo": "octocat/other", "branch": "main"}}
    async with dev_sign_in(gh, monkeypatch, **cookie) as c:
        assert (await c.get("/api/board")).json()["board_repo"] == BOARD


async def test_a_repo_that_only_shares_the_name_is_not_a_board(gh, monkeypatch):
    gh.add(BOARD, {"README.md": "not one"})
    async with dev_sign_in(gh, monkeypatch) as c:
        assert (await c.get("/api/board")).json()["board_repo"] is None


# ---- the store itself ----


def test_blob_sha_matches_git():
    assert blob_sha(b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"


def test_ids_match_the_browser_and_the_phone():
    """Hard-coded from the TypeScript `idFor`, which is the one in the APK too."""
    assert id_for("ideabrd") == 759392415
    assert id_for("trout-temps") == 312145875
    assert id_for("a") == 1913001110
    assert id_for("") == 1083068130


async def test_only_board_paths_can_be_written(board):
    with pytest.raises(ValueError):
        await commit_board(BOARD, "main", lambda b: {"src/x": b"y"}, "m", token="tok")
    assert not board.messages


async def test_an_empty_listing_is_not_believed(board, gh):
    """A commit GitHub can't list yet must not become a remembered empty board."""
    board.head = "not-visible-yet"
    with pytest.raises(GitHubError):
        await read_board(BOARD, token="tok")
    assert store.cached_board(BOARD) is None


async def test_a_repo_with_no_commits_is_explained(gh):
    gh.add(BOARD, head=None)
    assert (await read_board(BOARD, token="tok")).tiles == []
    with pytest.raises(GitHubError, match="no commits"):
        await commit_board(BOARD, "main", lambda b: {MARKER_FILE: b"x"}, "m", token="tok")


async def test_giving_up_after_losing_every_race(client, board, gh, monkeypatch):
    async def no_wait(_s):
        pass

    monkeypatch.setattr(store.asyncio, "sleep", no_wait)
    made = await add(client, "A")

    class Always:
        def __bool__(self):
            return True

        def __call__(self):
            gh.push(board, "x", str(len(board.messages)))
            gh.on_write = self

    gh.on_write = Always()
    r = await client.patch(f"/api/ideas/{made['id']}", json={"progress": 5})
    assert r.status_code == 409

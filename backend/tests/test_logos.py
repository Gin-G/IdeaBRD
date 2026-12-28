"""Tile images: a file beside the IDEA.md they belong to, in either repo."""

from __future__ import annotations

import pytest

from app.logos import MAX_LOGO_BYTES
from tests.test_ideas import FILE, add


def png(data=b"PNG", kind="image/png"):
    return {"file": ("x", data, kind)}


async def linked_idea(client, gh, **files):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE, **{k.replace("__", "."): v for k, v in files.items()}})
    return repo, await add(client, "Hello", github_repo="octocat/hello")


async def test_a_held_ideas_logo_lives_on_the_board(client, board):
    idea = await add(client, "A")
    assert idea["logo_url"] is None
    first = (await client.put(f"/api/ideas/{idea['id']}/logo", files=png())).json()["logo_url"]
    r = await client.get(first)
    assert (r.content, r.headers["content-type"]) == (b"PNG", "image/png")
    assert board.files["ideas/a/idea_logo.png"] == b"PNG"
    # Another format replaces it, and the address changes so no cache keeps it.
    second = await client.put(f"/api/ideas/{idea['id']}/logo", files=png(b"JPG", "image/jpeg"))
    assert second.json()["logo_url"] != first
    assert [p for p in board.files if "logo" in p] == ["ideas/a/idea_logo.jpg"]
    assert (await client.delete(f"/api/ideas/{idea['id']}/logo")).json()["logo_url"] is None
    assert not [p for p in board.files if "logo" in p]


async def test_a_linked_ideas_logo_lives_in_its_repo(client, board, gh):
    repo, idea = await linked_idea(client, gh, idea_logo__png=b"OLD")
    assert (await client.get(idea["logo_url"])).content == b"OLD"
    r = await client.put(f"/api/ideas/{idea['id']}/logo", files=png(b"NEW", "image/webp"))
    assert (await client.get(r.json()["logo_url"])).content == b"NEW"
    assert {p for p in repo.files if "logo" in p} == {"idea_logo.webp"}
    assert not [p for p in board.files if "logo" in p]
    r = await client.delete(f"/api/ideas/{idea['id']}/logo")
    assert r.json()["logo_url"] is None and set(repo.files) == {"IDEA.md"}


async def test_a_logo_removed_in_the_repo_leaves_the_tile(client, gh):
    repo, idea = await linked_idea(client, gh, idea_logo__png=b"OLD")
    gh.push(repo, "idea_logo.png", None)
    assert (await client.get(f"/api/ideas/{idea['id']}")).json()["logo_url"] is None


async def test_a_lagging_listing_does_not_bring_back_an_old_logo(client, gh):
    repo, idea = await linked_idea(client, gh, idea_logo__png=b"OLD")
    new = (await client.put(f"/api/ideas/{idea['id']}/logo", files=png(b"NEW"))).json()["logo_url"]
    repo.lag = 1
    assert (await client.get(f"/api/ideas/{idea['id']}")).json()["logo_url"] == new


async def test_an_oversized_logo_in_a_repo_is_skipped(client, gh):
    _, idea = await linked_idea(client, gh, idea_logo__png=b"x" * (MAX_LOGO_BYTES + 1))
    assert idea["logo_url"] is None


async def test_an_untracked_repo_gets_no_logo_until_it_gets_the_idea(client, board, gh):
    repo = gh.add("octocat/bare", {"README.md": "x"})
    idea = await add(client, "W", github_repo="octocat/bare")
    r = await client.put(f"/api/ideas/{idea['id']}/logo", files=png())
    assert r.json()["logo_url"] and set(repo.files) == {"README.md"}
    await client.post(f"/api/ideas/{idea['id']}/sync?init=true")
    assert repo.files["idea_logo.png"] == b"PNG" and "ideas/w/idea_logo.png" not in board.files


@pytest.mark.parametrize(
    ("data", "kind", "code"),
    [
        (b"<svg/>", "image/svg+xml", 415),
        (b"", "image/png", 400),
        (b"x" * (MAX_LOGO_BYTES + 1), "image/png", 413),
    ],
)
async def test_unusable_uploads_are_refused(client, data, kind, code):
    idea = await add(client, "A")
    r = await client.put(f"/api/ideas/{idea['id']}/logo", files=png(data, kind))
    assert r.status_code == code

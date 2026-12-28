"""The public page: a board owner's flagged ideas, read from git, shown to anyone.

Most of what is tested here is what must NOT leave: unflagged tiles, notes past
the first paragraph, to-do text, and the names of private repos. The page reads
private repos on behalf of anonymous visitors, so every one of those is a leak
if it regresses.
"""

from __future__ import annotations

import json

import pytest

from app import sessions
from app.config import settings
from app.ideafile import render_idea_file, render_reference_file
from app.routers.public import summarize
from tests.conftest import BOARD


def test_the_summary_is_the_first_paragraph_as_plain_text():
    notes = (
        "**Bold** pitch with a [link](https://x.example) and `code`.\n"
        "Same paragraph.\n\nSecrets live in OpenBao at hench/plaid."
    )
    assert summarize(notes) == "Bold pitch with a link and code. Same paragraph."


def _board_file(title, notes, **kw):
    return render_idea_file(
        title=title,
        notes=notes,
        status="active",
        progress=10,
        todos=[("done one", True), ("open one", False)],
        color="#123456",
        **kw,
    )


@pytest.fixture
def published(gh, board):
    files = {
        "ideas/shown/IDEA.md": _board_file(
            "Shown",
            "The pitch, live at https://notes-link.example.\n\nInternal detail.",
            rank="c",
            public=True,
            site="shown.example",
            site_public=True,
        ),
        "ideas/shown/idea_logo.png": "PNG",
        "ideas/hidden/IDEA.md": _board_file("Hidden", "Not for you.", rank="d"),
        "ideas/hidden/idea_logo.png": "PNG",
        "ideas/secret-repo/IDEA.md": render_reference_file(
            repo="octocat/secret-thing", rank="e", color="#123456", public=True
        ),
        "ideas/oss/IDEA.md": render_reference_file(
            repo="octocat/oss", rank="f", color="#123456", public=True
        ),
    }
    for path, text in files.items():
        gh.push(board, path, text)
    text = render_idea_file(
        title="Linked",
        notes="Linked pitch.\n\nLinked internals.",
        status="done",
        progress=100,
        todos=[("a", True)],
        site="behind-login.example",
    )
    gh.add("octocat/secret-thing", {"IDEA.md": text})
    gh.add("octocat/oss", {"IDEA.md": text}, private=False)


async def test_the_page_shows_flagged_ideas_and_nothing_else(published, me, anon):
    sessions.create(me)
    r = await anon.get("/api/public/OctoCat")  # login is case-insensitive
    assert r.status_code == 200
    by_slug = {i["slug"]: i for i in r.json()["ideas"]}
    assert list(by_slug) == ["shown", "secret-repo", "oss"]  # board order, no "hidden"

    shown = by_slug["shown"]
    assert shown["summary"] == "The pitch, live at https://notes-link.example."
    assert shown["site_url"] == "https://shown.example"  # the field, not the notes
    assert (shown["todos_done"], shown["todos_total"]) == (1, 2)
    assert shown["logo_url"] == "/api/public/octocat/logo/shown"
    assert by_slug["oss"]["repo_url"] == "https://github.com/octocat/oss"
    assert by_slug["oss"]["site_url"] is None  # has a site, not marked public
    assert by_slug["secret-repo"]["repo_url"] is None

    raw = json.dumps(r.json())
    for leak in ("Internal detail", "Linked internals", "Not for you", "open one",
                 "secret-thing", "tok", "behind-login"):
        assert leak not in raw, leak


async def test_a_logo_is_served_only_for_a_public_tile(published, me, anon):
    sessions.create(me)
    ok = await anon.get("/api/public/octocat/logo/shown")
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/png"
    assert (await anon.get("/api/public/octocat/logo/hidden")).status_code == 404


async def test_a_page_is_built_once_per_cache_window(published, me, anon, gh):
    sessions.create(me)
    await anon.get("/api/public/octocat")
    calls = len(gh.calls)
    await anon.get("/api/public/octocat")
    assert len(gh.calls) == calls


async def test_with_the_owner_away_only_the_configured_board_is_read(published, anon, monkeypatch):
    assert (await anon.get("/api/public/octocat")).status_code == 404
    monkeypatch.setattr(settings, "github_token", "tok")
    assert (await anon.get("/api/public/octocat")).status_code == 404
    monkeypatch.setattr(settings, "board_repo", BOARD)
    assert len((await anon.get("/api/public/octocat")).json()["ideas"]) == 3
    assert (await anon.get("/api/public/nobody")).status_code == 404


async def test_a_server_token_that_stopped_working_is_not_a_missing_page(
    published, anon, monkeypatch
):
    monkeypatch.setattr(settings, "github_token", "expired")
    monkeypatch.setattr(settings, "board_repo", BOARD)
    assert (await anon.get("/api/public/octocat")).status_code == 503

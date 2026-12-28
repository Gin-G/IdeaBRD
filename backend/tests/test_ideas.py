"""Ideas through the API, with git as the only place anything is kept."""

from __future__ import annotations

import pytest

from app import linked, sessions, store
from app.ideafile import parse_idea_file
from app.sessions import Session
from tests.conftest import BOARD, client_for

FILE = "---\nstatus: active\nprogress: 40\n---\n\n# Hello\n\nFirst.\n\nSecond.\n\n## Todos\n\n- [x] one\n- [ ] two\n"


def held(board, slug):
    return parse_idea_file(board.text(f"ideas/{slug}/IDEA.md"))


async def add(client, title, **kw):
    r = await client.post("/api/ideas", json={"title": title, **kw})
    assert r.status_code == 201, r.text
    return r.json()


async def titles(client):
    return [i["title"] for i in (await client.get("/api/ideas")).json()]


# ---- ideas the board holds ----


async def test_an_idea_is_a_file_in_the_board_repo(client, board):
    made = await add(client, "My idea", notes="Some notes.", status="active", progress=20)

    file = held(board, "my-idea")
    assert (file.title, file.notes, file.status, file.progress) == (
        "My idea",
        "Some notes.",
        "active",
        20,
    )
    assert made["id"] == store.id_for("my-idea")
    assert (await client.get(f"/api/ideas/{made['id']}")).json()["notes"] == "Some notes."


async def test_a_restart_loses_nothing(client, me, board):
    """The whole point: with every cache and session gone, git still has it."""
    made = await add(client, "Durable", notes="Kept.")
    store.clear_cache()
    linked.clear_cache()
    sessions.clear()

    async with client_for(Session(login="octocat", token="tok", board_repo=BOARD)) as again:
        assert (await again.get(f"/api/ideas/{made['id']}")).json()["notes"] == "Kept."


async def test_new_ideas_go_last_and_get_their_own_directory(client, board):
    for title in ("Same", "Same", "Other"):
        await add(client, title)
    assert await titles(client) == ["Same", "Same", "Other"]
    assert {"ideas/same/IDEA.md", "ideas/same-2/IDEA.md"} <= set(board.files)


async def test_one_edit_is_one_commit_and_no_edit_is_none(client, board):
    made = await add(client, "A")
    before = len(board.messages)
    body = {"status": "active", "color": "#ec4899", "public": True}
    r = await client.patch(f"/api/ideas/{made['id']}", json=body)
    assert (r.json()["status"], r.json()["color"], r.json()["public"]) == tuple(body.values())
    assert len(board.messages) == before + 1
    await client.patch(f"/api/ideas/{made['id']}", json=body)
    assert len(board.messages) == before + 1


async def test_retitling_moves_no_directory(client, board):
    made = await add(client, "Before")
    r = await client.patch(f"/api/ideas/{made['id']}", json={"title": "After"})
    assert r.json()["id"] == made["id"] and r.json()["title"] == "After"
    assert "ideas/before/IDEA.md" in board.files


async def test_reordering_rewrites_one_file(client, board):
    ids = [(await add(client, t))["id"] for t in ("one", "two", "three", "four")]
    before = dict(board.files)
    order = [ids[3], *ids[:3]]
    r = await client.patch(
        "/api/ideas/reorder", json=[{"id": i, "position": n} for n, i in enumerate(order)]
    )
    assert r.status_code == 204
    assert await titles(client) == ["four", "one", "two", "three"]
    changed = {p for p, d in board.files.items() if before.get(p) != d}
    assert changed == {"ideas/four/IDEA.md"}


async def test_deleting_removes_the_directory_and_nothing_else(client, board, gh):
    keep = await add(client, "Keep")
    gone = await add(client, "Gone")
    gh.push(board, "notes.txt", "mine")
    assert (await client.delete(f"/api/ideas/{gone['id']}")).status_code == 204
    assert not [p for p in board.files if p.startswith("ideas/gone/")]
    assert "notes.txt" in board.files
    assert [i["id"] for i in (await client.get("/api/ideas")).json()] == [keep["id"]]
    assert (await client.get(f"/api/ideas/{gone['id']}")).status_code == 404


async def test_a_commit_made_in_the_repo_shows_up(client, board, gh):
    await add(client, "A")
    gh.push(board, "ideas/by-hand/IDEA.md", '---\nstatus: paused\nrank: "z"\n---\n\n# By hand\n')
    assert await titles(client) == ["A", "By hand"]


async def test_a_commit_that_beats_ours_is_kept(client, board, gh):
    made = await add(client, "A")
    gh.on_write = lambda: gh.push(board, "ideas/theirs/IDEA.md", "# Theirs\n")
    r = await client.patch(f"/api/ideas/{made['id']}", json={"progress": 70})
    assert r.status_code == 200
    assert held(board, "a").progress == 70
    assert "ideas/theirs/IDEA.md" in board.files


async def test_an_edit_does_not_flicker_back_when_github_lags(client, board):
    made = await add(client, "A")
    await client.patch(f"/api/ideas/{made['id']}", json={"progress": 70})
    board.lag = 3
    assert (await client.get(f"/api/ideas/{made['id']}")).json()["progress"] == 70


async def test_a_github_failure_is_reported_and_nothing_pretends_otherwise(client, board):
    made = await add(client, "A")
    board.read_only = True
    r = await client.patch(f"/api/ideas/{made['id']}", json={"progress": 70})
    assert r.status_code == 403 and "write access" in r.json()["detail"]
    assert (await client.get(f"/api/ideas/{made['id']}")).json()["progress"] == 0


@pytest.mark.parametrize(
    "bad", [{"status": "someday"}, {"color": "red"}, {"progress": 101}, {"site": "not a site"}]
)
async def test_what_the_file_cannot_hold_is_refused(client, bad):
    assert (await client.post("/api/ideas", json={"title": "A", **bad})).status_code == 422


async def test_a_title_stays_on_one_line(client, board):
    await add(client, "Two\nlines")
    assert held(board, "two-lines").title == "Two lines"


# ---- ideas with a repo of their own ----


async def test_a_linked_idea_is_read_from_its_repo_and_only_referenced(client, board, gh):
    gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "ignored", github_repo="https://github.com/octocat/hello.git")
    assert (made["title"], made["progress"], made["github_repo"]) == ("Hello", 40, "octocat/hello")
    assert [t["text"] for t in made["todos"]] == ["one", "two"]
    assert made["git_file_missing"] is False
    file = held(board, "ignored")
    assert file.repo == "octocat/hello" and file.status is None and not file.todos


async def test_editing_a_linked_idea_commits_to_its_repo(client, board, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    before = len(board.messages)
    await client.patch(f"/api/ideas/{made['id']}", json={"progress": 55})
    file = parse_idea_file(repo.text("IDEA.md"))
    assert file.progress == 55 and file.notes == "First.\n\nSecond."
    # Nobody else's board position belongs in the idea's own file.
    assert file.rank is None and file.color is None
    assert len(board.messages) == before


async def test_colour_and_public_belong_to_the_board(client, board, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    r = await client.patch(f"/api/ideas/{made['id']}", json={"color": "#ec4899", "public": True})
    assert r.json()["public"] is True
    assert held(board, "hello").public and held(board, "hello").color == "#ec4899"
    assert repo.text("IDEA.md") == FILE


async def test_opening_an_idea_always_looks(client, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    gh.push(repo, "IDEA.md", FILE.replace("progress: 40", "progress: 90").replace("- [ ] two\n", ""))
    seen = (await client.get(f"/api/ideas/{made['id']}")).json()
    assert seen["progress"] == 90 and [t["text"] for t in seen["todos"]] == ["one"]


async def test_the_form_sending_everything_back_undoes_nothing(client, gh):
    """The edit dialog posts every field. Only what was changed in it is an edit."""
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    gh.push(repo, "IDEA.md", FILE.replace("progress: 40", "progress: 90").replace("# Hello", "# Renamed"))
    r = await client.patch(
        f"/api/ideas/{made['id']}",
        json={"title": "Hello", "status": "done", "progress": 40, "github_repo": "octocat/hello"},
    )
    assert (r.json()["title"], r.json()["status"], r.json()["progress"]) == ("Renamed", "done", 90)


async def test_notes_edited_on_both_sides_keep_both(client, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    gh.push(repo, "IDEA.md", FILE.replace("First.", "First, by them."))
    r = await client.patch(
        f"/api/ideas/{made['id']}", json={"notes": "First.\n\nSecond, by me."}
    )
    assert r.json()["notes"] == "First, by them.\n\nSecond, by me."


async def test_a_push_that_beats_ours_is_built_on(client, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    gh.on_write = lambda: gh.push(repo, "IDEA.md", FILE.replace("- [ ] two", "- [ ] two\n- [ ] three"))
    await client.patch(f"/api/ideas/{made['id']}", json={"progress": 55})
    file = parse_idea_file(repo.text("IDEA.md"))
    assert file.progress == 55 and [t.text for t in file.todos] == ["one", "two", "three"]


async def test_lag_on_a_linked_repo_does_not_undo_an_edit(client, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    await client.patch(f"/api/ideas/{made['id']}", json={"progress": 55})
    repo.lag = 2
    assert (await client.get(f"/api/ideas/{made['id']}")).json()["progress"] == 55


async def test_an_unreadable_repo_is_an_error_not_an_empty_idea(client, board, gh):
    """Taking it for "no IDEA.md" would write a second copy onto the board."""
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    before = dict(board.files)
    repo.down = True
    seen = (await client.get(f"/api/ideas/{made['id']}")).json()
    assert seen["title"] == "Hello" and seen["git_sync_error"] and not seen["git_file_missing"]
    linked.clear_cache()
    r = await client.patch(f"/api/ideas/{made['id']}", json={"notes": "lost?"})
    assert r.status_code == 502
    assert board.files == before
    assert len((await client.get("/api/ideas")).json()) == 1


async def test_a_board_is_listed_without_reading_what_has_not_moved(client, gh):
    gh.add("octocat/hello", {"IDEA.md": FILE})
    await add(client, "Hello", github_repo="octocat/hello")
    gh.calls.clear()
    await client.get("/api/ideas")
    assert len(gh.calls) == 1  # the board's head, and that it is where it was


# ---- a repo with no IDEA.md yet ----


async def test_no_file_is_added_until_somebody_says_so(client, board, gh):
    repo = gh.add("octocat/bare", {"README.md": "# bare"})
    made = await add(client, "Waiting", notes="Typed here.", github_repo="octocat/bare")
    assert made["git_file_missing"] and made["title"] == "Waiting"
    await client.patch(f"/api/ideas/{made['id']}", json={"progress": 10})
    assert set(repo.files) == {"README.md"}
    # The board has it meanwhile, so nothing typed depends on this process.
    assert held(board, "waiting").notes == "Typed here." and held(board, "waiting").progress == 10

    r = await client.post(f"/api/ideas/{made['id']}/sync?init=true")
    assert r.json()["git_file_missing"] is False and r.json()["git_sync_error"] is None
    assert parse_idea_file(repo.text("IDEA.md")).notes == "Typed here."
    assert held(board, "waiting").status is None  # now a reference


async def test_a_deleted_idea_file_is_not_put_back_by_an_edit(client, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Hello", github_repo="octocat/hello")
    gh.push(repo, "IDEA.md", None)
    r = await client.patch(f"/api/ideas/{made['id']}", json={"progress": 55})
    assert r.json()["git_file_missing"] and "IDEA.md" not in repo.files


async def test_sync_needs_a_repo(client):
    made = await add(client, "A")
    assert (await client.post(f"/api/ideas/{made['id']}/sync")).status_code == 400


# ---- moving between them ----


async def test_an_idea_can_be_given_a_repo(client, board, gh):
    made = await add(client, "Grows up", notes="N", color="#ec4899")
    await client.post(f"/api/ideas/{made['id']}/todos", json={"text": "first"})
    await client.put(f"/api/ideas/{made['id']}/logo", files={"file": ("a.png", b"PNG", "image/png")})
    r = await client.post(f"/api/ideas/{made['id']}/repo", json={"name": "grows-up", "org": "acme"})
    assert r.status_code == 200 and r.json()["github_repo"] == "acme/grows-up"
    assert r.json()["id"] == made["id"] and r.json()["color"] == "#ec4899"
    repo = gh.repos["acme/grows-up"]
    assert repo.private and repo.files["idea_logo.png"] == b"PNG"
    assert [t.text for t in parse_idea_file(repo.text("IDEA.md")).todos] == ["first"]
    assert held(board, "grows-up").status is None
    assert "ideas/grows-up/idea_logo.png" not in board.files

    again = await client.post(f"/api/ideas/{made['id']}/repo", json={"name": "x"})
    assert again.status_code == 400


async def test_a_refused_repo_name_changes_nothing(client, board, gh):
    gh.add("octocat/taken")
    made = await add(client, "A", notes="N")
    r = await client.post(f"/api/ideas/{made['id']}/repo", json={"name": "taken"})
    assert r.status_code == 422 and "already exists" in r.json()["detail"]
    assert held(board, "a").repo is None and held(board, "a").notes == "N"


async def test_unlinking_brings_the_idea_home(client, board, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE, "idea_logo.png": b"PNG"})
    made = await add(client, "Hello", github_repo="octocat/hello")
    r = await client.patch(f"/api/ideas/{made['id']}", json={"github_repo": None})
    assert r.json()["github_repo"] is None and r.json()["progress"] == 40
    assert held(board, "hello").notes == "First.\n\nSecond."
    assert board.files["ideas/hello/idea_logo.png"] == b"PNG"
    assert repo.text("IDEA.md") == FILE


async def test_linking_a_repo_that_has_an_idea_adopts_it(client, board, gh):
    gh.add("octocat/hello", {"IDEA.md": FILE})
    made = await add(client, "Mine", notes="mine")
    r = await client.patch(f"/api/ideas/{made['id']}", json={"github_repo": "octocat/hello"})
    assert r.json()["title"] == "Hello" and held(board, "mine").status is None


# ---- who may see what ----


async def test_everything_needs_a_session(anon):
    for path in ("/api/ideas", "/api/ideas/1", "/api/board", "/api/auth/me", "/api/ideas/1/logo"):
        assert (await anon.get(path)).status_code == 401, path


async def test_one_persons_cache_never_answers_another(client, board, gh):
    gh.logins["other"] = "mallory"
    gh.add("octocat/hello", {"IDEA.md": FILE})
    await add(client, "Hello", github_repo="octocat/hello")
    await client.get("/api/ideas")

    # Pointing at somebody's private board gets nothing.
    async with client_for(Session(login="mallory", token="other", board_repo=BOARD)) as c:
        assert (await c.get("/api/ideas")).json() == []
    # Nor does linking their private repo from a board of one's own.
    gh.add("mallory/b", {".ideabrd": "{}"}, tokens={"other"})
    async with client_for(Session(login="mallory", token="other", board_repo="mallory/b")) as c:
        made = await add(c, "Peek", github_repo="octocat/hello")
        assert made["notes"] == "" and made["title"] == "Peek"
        assert (await c.get(f"/api/ideas/{made['id']}/github")).status_code == 404


async def test_without_a_board_there_is_nothing_and_nowhere_to_add(gh):
    async with client_for(Session(login="octocat", token="tok")) as c:
        assert (await c.get("/api/ideas")).json() == []
        r = await c.post("/api/ideas", json={"title": "A"})
        assert r.status_code == 409 and "board repo" in r.json()["detail"]


# ---- the GitHub panels ----


async def test_the_panels_read_with_the_persons_own_token(client, gh):
    repo = gh.add("octocat/hello", {"IDEA.md": FILE})
    repo.pulls = [{"number": 7, "title": "PR", "html_url": "u", "user": {"login": "x"}}]
    made = await add(client, "Hello", github_repo="octocat/hello")
    info = (await client.get(f"/api/ideas/{made['id']}/github")).json()
    assert info["stars"] == 3 and info["last_commit_message"] == "latest"
    assert (await client.get(f"/api/ideas/{made['id']}/pulls")).json()[0]["number"] == 7
    plain = await add(client, "Plain")
    assert (await client.get(f"/api/ideas/{plain['id']}/pulls")).status_code == 404

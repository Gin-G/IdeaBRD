"""The GitHub client, against GitHub.

Every other test here mocks the API, and mocks agree with whatever the code
believes. That is exactly how the board publisher shipped with a green suite
and could not make its first commit: GitHub rejects *all* git data writes to a
repo with no commits, and no mock had ever said so.

So this suite talks to the real thing. It creates a throwaway repository, puts
a board in it, reads it back through a different API than it was written with,
and deletes the repo at the end. It is skipped unless a token is provided,
because a test that needs credentials must never be the reason a pull request
goes red for someone who does not have them.

Run it with:

    IDEABRD_GITHUB_TOKEN=ghp_… pytest tests/live -m live

The token needs ``repo`` and ``delete_repo``. Use a throwaway account or an
organisation you don't mind having a repo appear in for thirty seconds.
"""

from __future__ import annotations

import asyncio
import os
import time

import pytest

from app import store
from app.github import (
    create_issue,
    delete_file,
    delete_repo,
    get_file,
    list_issues,
    list_pulls,
    put_file,
    update_issue,
)
from app.sessions import Session
from app.store import read_board
from tests.conftest import client_for

TOKEN = os.environ.get("IDEABRD_GITHUB_TOKEN", "")
ORG = os.environ.get("IDEABRD_GITHUB_ORG") or None

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(not TOKEN, reason="IDEABRD_GITHUB_TOKEN is not set"),
]


async def _eventually(call, *, until, what, attempts=10, delay=1.0):
    """Retry until GitHub agrees with itself.

    Creating an issue and listing issues are not read-your-writes consistent:
    the create returns #1 and the list is still empty a moment later. That is
    GitHub's behaviour, not a bug in the client — the same call a few seconds
    on returns it — so the suite waits rather than reporting a failure that
    says nothing about this code.
    """
    last = None
    for _ in range(attempts):
        last = await call()
        if until(last):
            return last
        await asyncio.sleep(delay)
    raise AssertionError(f"Gave up waiting for {what}; last saw {last!r}")


@pytest.fixture
async def throwaway_repo():
    """A real repository, created for one test and deleted afterwards."""
    from app.github import create_repo

    name = f"ideabrd-live-{int(time.time())}"
    full_name, branch = await create_repo(
        name,
        org=ORG,
        private=True,
        description="IdeaBRD live test — safe to delete",
        token=TOKEN,
    )
    try:
        yield full_name, branch
    finally:
        # Deleting needs `delete_repo`, which a token with plain `repo` does
        # not have. That is a reason to leave a repository behind and say so,
        # not a reason to fail a suite that has already done its job.
        try:
            await delete_repo(full_name, token=TOKEN)
        except Exception as exc:
            print(
                f"\nCould not delete {full_name}: {exc}\n"
                f"Delete it by hand, or give the token the `delete_repo` scope.",
            )


@pytest.mark.asyncio
async def test_an_idea_lives_its_life_in_a_fresh_repo(throwaway_repo):
    """The API's whole write path, on a repo GitHub only just made."""
    full_name, branch = throwaway_repo
    me = Session(login=full_name.split("/")[0], token=TOKEN)
    async with client_for(me) as client:
        r = await client.put("/api/board", json={"board_repo": full_name, "opt_in": True})
        assert r.status_code == 200, r.text

        made = (await client.post("/api/ideas", json={"title": "Live one", "notes": "first"})).json()
        other = (await client.post("/api/ideas", json={"title": "Live two"})).json()
        todo = (await client.post(f"/api/ideas/{made['id']}/todos", json={"text": "try"})).json()
        assert (await client.patch(f"/api/todos/{todo['id']}", json={"done": True})).json()["done"]
        await client.patch(f"/api/ideas/{made['id']}", json={"progress": 40})
        await client.patch(
            "/api/ideas/reorder",
            json=[{"id": other["id"], "position": 0}, {"id": made["id"], "position": 1}],
        )
        r = await client.put(
            f"/api/ideas/{made['id']}/logo", files={"file": ("a.png", b"not-really", "image/png")}
        )
        assert (await client.get(r.json()["logo_url"])).content == b"not-really"

        # Read back with nothing remembered, rather than trusting the writer.
        store.clear_cache()
        listed = await _eventually(
            lambda: read_board(full_name, branch, token=TOKEN),
            until=lambda b: b.by_slug("live-one") and b.by_slug("live-one").logo_sha,
            what="the board to be readable",
        )
        assert [t.slug for t in listed.tiles] == ["live-two", "live-one"]
        file = listed.by_slug("live-one").file
        assert (file.notes, file.progress, file.todos[0].done) == ("first", 40, True)

        assert (await client.delete(f"/api/ideas/{other['id']}")).status_code == 204
        ideas = (await client.get("/api/ideas")).json()
        assert [i["title"] for i in ideas] == ["Live one"]


@pytest.mark.asyncio
async def test_contents_and_issues_round_trip(throwaway_repo):
    full_name, _branch = throwaway_repo

    sha = await put_file(
        full_name, "IDEA.md", "# Live\n\n## Todos\n", "add idea file", token=TOKEN
    )
    found = await get_file(full_name, "IDEA.md", token=TOKEN)
    assert found is not None and found[1] == sha

    issue = await create_issue(full_name, "Live issue", "body", token=TOKEN)
    assert issue.number > 0
    listed = await _eventually(
        lambda: list_issues(full_name, token=TOKEN),
        until=lambda found: issue.number in found,
        what=f"issue #{issue.number} to appear in the list",
    )
    assert listed[issue.number].title == "Live issue"

    closed = await update_issue(full_name, issue.number, state="closed", token=TOKEN)
    assert closed.state == "closed"

    assert await list_pulls(full_name, token=TOKEN) == []

    await delete_file(full_name, "IDEA.md", "remove idea file", sha=sha, token=TOKEN)
    assert await get_file(full_name, "IDEA.md", token=TOKEN) is None

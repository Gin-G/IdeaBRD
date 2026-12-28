"""The GitHub webhook receiver.

The endpoint is public, so the first tests are the important ones: an unsigned
request must not be able to change what anybody sees.
"""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest

from app import sessions, store
from app.config import settings
from app.realtime import manager
from tests.conftest import BOARD
from tests.fakegithub import issue
from tests.test_ideas import FILE, add

REPO = "octocat/hello"
SECRET = "webhook-secret"


@pytest.fixture
def hooks(monkeypatch):
    monkeypatch.setattr(settings, "github_webhook_secret", SECRET)


@pytest.fixture
def heard(monkeypatch):
    messages = []

    async def send(login, message):
        messages.append((login, message))

    monkeypatch.setattr(manager, "send", send)
    return messages


async def post(client, event, payload, secret=SECRET):
    body = json.dumps({"repository": {"full_name": REPO, "default_branch": "main"}, **payload}).encode()
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return await client.post(
        "/api/webhooks/github",
        content=body,
        headers={"X-Hub-Signature-256": signature, "X-GitHub-Event": event},
    )


def pushed(path="IDEA.md", ref="refs/heads/main", **kw):
    return {"ref": ref, "commits": [{"modified": [path]}], **kw}


async def test_it_refuses_to_run_without_a_secret(anon):
    assert (await post(anon, "ping", {})).status_code == 503


async def test_wrong_and_missing_signatures_are_rejected(anon, hooks):
    assert (await post(anon, "ping", {}, secret="wrong")).status_code == 401
    r = await anon.post("/api/webhooks/github", content=b"{}", headers={"X-GitHub-Event": "push"})
    assert r.status_code == 401


async def test_ping_and_events_of_no_interest(anon, hooks):
    assert (await post(anon, "ping", {})).json()["handled"] is True
    assert (await post(anon, "star", {"action": "created"})).json()["handled"] is False


async def test_an_issue_event_reaches_an_open_board(client, gh, hooks, heard):
    repo = gh.add(REPO, {"IDEA.md": FILE.replace("two", "two (#12)")})
    repo.issues[12] = issue(REPO, 12, "two")
    idea = await add(client, "Hello", github_repo=REPO)
    await client.get(f"/api/ideas/{idea['id']}")
    heard.clear()

    # The listing still has it open: GitHub's list can trail its own webhook.
    closed = issue(REPO, 12, "two", "closed", labels=[{"name": "bug"}], comments=1)
    r = await post(client, "issues", {"action": "closed", "issue": closed})
    assert r.json()["ideas"] == 1
    assert heard == [("octocat", {"type": "idea", "action": "updated", "id": idea["id"]})]
    todo = (await client.get(f"/api/ideas/{idea['id']}")).json()["todos"][1]
    assert todo["done"] is True and todo["github_issue_labels"] == ["bug"]

    await post(client, "issues", {"action": "deleted", "issue": closed})
    todo = (await client.get(f"/api/ideas/{idea['id']}")).json()["todos"][1]
    assert todo["text"] == "two" and todo["done"] is False


async def test_a_push_to_an_ideas_repo_refreshes_its_tile(client, gh, hooks, heard):
    repo = gh.add(REPO, {"IDEA.md": FILE})
    await add(client, "Hello", github_repo=REPO)
    heard.clear()
    gh.push(repo, "IDEA.md", FILE.replace("progress: 40", "progress: 90"))
    assert (await post(client, "push", pushed())).json()["ideas"] == 1
    assert len(heard) == 1
    assert (await client.get("/api/ideas")).json()[0]["progress"] == 90


async def test_pushes_that_move_no_tile_say_nothing(client, gh, hooks, heard):
    repo = gh.add(REPO, {"IDEA.md": FILE})
    idea = await add(client, "Hello", github_repo=REPO)
    await client.patch(f"/api/ideas/{idea['id']}", json={"progress": 55})
    heard.clear()
    await post(client, "push", pushed())  # our own commit, coming back
    calls = len(gh.calls)
    gh.push(repo, "IDEA.md", FILE)
    await post(client, "push", pushed("src/main.py"))
    await post(client, "push", pushed(ref="refs/heads/feature"))
    assert heard == [] and len(gh.calls) == calls


async def test_a_push_to_the_board_itself(client, board, gh, hooks, heard):
    await add(client, "A")
    heard.clear()
    where = {"repository": {"full_name": BOARD, "default_branch": "main"}}
    await post(client, "push", {**pushed("ideas/a/IDEA.md", after=board.head), **where})
    assert heard == []
    after = gh.push(board, "ideas/b/IDEA.md", "# B\n")
    await post(client, "push", {**pushed("ideas/b/IDEA.md", after=after), **where})
    assert heard == [("octocat", {"type": "board"})]


async def test_with_nobody_signed_in_there_is_nothing_to_do(client, gh, hooks):
    gh.add(REPO, {"IDEA.md": FILE})
    await add(client, "Hello", github_repo=REPO)
    sessions.clear()
    store.clear_cache()
    calls = len(gh.calls)
    assert (await post(client, "push", pushed())).json()["ideas"] == 0
    assert len(gh.calls) == calls

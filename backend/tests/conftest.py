from __future__ import annotations

import base64
import json
import os

# Configure the app for tests BEFORE importing it.
os.environ["SESSION_SECRET"] = "test-secret"
for name in ("GITHUB_TOKEN", "GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET", "BOARD_REPO", "DEV_LOGIN"):
    os.environ.pop(name, None)

import itsdangerous
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app import github, linked, sessions, store
from app.boardrepo import MARKER_FILE
from app.main import app
from app.routers import auth as auth_router
from app.routers import public
from app.sessions import Session
from tests.fakegithub import FakeGitHub

BOARD = "octocat/ideabrd-board"


@pytest.fixture(autouse=True)
def _forget_everything():
    def forget():
        for module in (github, linked, store, public):
            module.clear_cache()
        sessions.clear()
        auth_router._handoffs.clear()

    forget()
    yield
    forget()


@pytest.fixture
def gh():
    """GitHub, with nothing in it."""
    fake = FakeGitHub()
    with respx.mock(assert_all_called=False) as router:
        fake.install(router)
        yield fake


@pytest.fixture
def board(gh):
    """octocat's board repo, empty but marked as a board."""
    return gh.add(BOARD, {MARKER_FILE: store.marker_content()})


def cookie_for(data: dict) -> str:
    signer = itsdangerous.TimestampSigner("test-secret")
    return signer.sign(base64.b64encode(json.dumps(data).encode())).decode()


def client_for(session: Session | None = None, **cookie) -> AsyncClient:
    """An HTTP client carrying a real signed cookie, not an overridden dependency."""
    data = dict(cookie)
    if session is not None:
        data["sid"] = sessions.create(session)
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        cookies={"session": cookie_for(data)} if data else None,
    )


@pytest.fixture
def me(gh):
    return Session(login="octocat", token="tok", name="Octo Cat", board_repo=BOARD)


@pytest.fixture
async def client(me, board):
    """octocat, signed in, with a board."""
    async with client_for(me) as c:
        yield c


@pytest.fixture
async def anon(gh):
    async with client_for() as c:
        yield c

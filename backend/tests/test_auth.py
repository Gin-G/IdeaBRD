"""Signing in, staying in, and handing a sign-in to the phone."""

from __future__ import annotations

import base64
import hashlib

import pytest

from app import sessions
from app.config import settings
from app.main import app
from app.routers import auth
from tests.conftest import client_for

VERIFIER = "a-secret-the-phone-generated-and-never-sent"
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")


class FakeOAuth:
    """What authlib does at the far end of the redirect."""

    async def authorize_access_token(self, request):
        return {"access_token": "tok"}

    async def get(self, path, token):
        class Reply:
            @staticmethod
            def json():
                return {"login": "octocat", "id": 1, "name": "Octo", "avatar_url": "a"}

        return Reply()


@pytest.fixture
def oauth(monkeypatch):
    monkeypatch.setattr(settings, "github_client_id", "id")
    monkeypatch.setattr(settings, "github_client_secret", "secret")
    monkeypatch.setattr(auth.oauth, "github", FakeOAuth(), raising=False)


async def test_health(anon):
    assert (await anon.get("/api/health")).json()["status"] == "ok"


async def test_a_github_sign_in_opens_the_board(anon, board, oauth):
    r = await anon.get("/api/auth/github/callback")
    assert r.status_code == 307 and r.headers["location"] == settings.frontend_url
    me = (await anon.get("/api/auth/me")).json()
    assert (me["login"], me["name"]) == ("octocat", "Octo")
    assert (await anon.get("/api/board")).json()["board_repo"] == board.name


async def test_the_token_never_reaches_the_browser(anon, board, oauth):
    r = await anon.get("/api/auth/github/callback")
    cookie = r.headers["set-cookie"].split("session=")[1].split(".")[0]
    assert "tok" not in base64.b64decode(cookie + "==").decode().replace("octocat", "")
    assert "httponly" in r.headers["set-cookie"].lower()


def test_a_token_is_not_printed_with_its_session():
    assert "sekrit" not in repr(sessions.Session(login="a", token="sekrit"))


async def test_signing_out_ends_the_session_on_the_server(anon, board, oauth):
    await anon.get("/api/auth/github/callback")
    old = dict(anon.cookies)
    await anon.post("/api/auth/logout")
    assert (await anon.get("/api/auth/me")).status_code == 401
    async with client_for() as thief:
        thief.cookies.update(old)
        assert (await thief.get("/api/auth/me")).status_code == 401
    assert sessions.count() == 0


async def test_there_is_no_way_in_unless_one_is_configured(anon, monkeypatch):
    """A missing OAuth app must not turn into everybody being the token's owner."""
    monkeypatch.setattr(settings, "github_token", "tok")
    assert (await anon.get("/api/auth/login")).status_code == 404
    assert (await anon.get("/api/auth/providers")).json() == {"github": False, "dev": False}


async def test_dev_login_never_applies_with_oauth_set_up(anon, oauth, monkeypatch):
    monkeypatch.setattr(settings, "dev_login", True)
    assert (await anon.get("/api/auth/providers")).json() == {"github": True, "dev": False}


def test_the_live_socket_needs_a_session():
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect), TestClient(app).websocket_connect("/api/ws"):
        pass


# ---- the phone ----


async def exchange(client, code, verifier=VERIFIER):
    return await client.post("/api/auth/android/exchange", json={"code": code, "verifier": verifier})


async def test_the_phone_gets_a_code_and_trades_it_for_the_token(oauth, gh):
    async with client_for(android_challenge=CHALLENGE) as c:
        r = await c.get("/api/auth/github/callback")
        location = r.headers["location"]
        assert "/api/auth/android/return?code=" in location and "tok" not in location.split("code=")[0]
        code = location.split("code=")[1]
        assert (await exchange(c, code)).json() == {"token": "tok", "login": "octocat"}
        assert (await exchange(c, code)).status_code == 404  # once


async def test_the_code_alone_is_worthless_and_a_guess_spends_it(anon):
    code = auth.offer_handoff(CHALLENGE, "tok", "octocat")
    r = await exchange(anon, code, "guessed")
    assert r.status_code == 403 and "tok" not in r.text
    assert (await exchange(anon, code)).status_code == 404


async def test_an_expired_code_is_refused(anon):
    code = auth.offer_handoff(CHALLENGE, "tok", "octocat")
    auth._handoffs[code].expires = 0
    assert (await exchange(anon, code)).status_code == 410


async def test_an_unknown_code_and_a_malformed_challenge(anon, oauth):
    assert (await exchange(anon, "never")).status_code == 404
    assert (await anon.get("/api/auth/android/start?challenge=../../etc")).status_code == 400


async def test_the_return_page_renders_without_a_code(anon):
    r = await anon.get("/api/auth/android/return")
    assert r.status_code == 200 and "Signed in" in r.text

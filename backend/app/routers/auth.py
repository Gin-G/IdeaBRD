from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass, field

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import sessions
from app.auth import SESSION_KEY, current_session, oauth, sign_in
from app.config import settings
from app.github import whoami
from app.schemas import UserOut
from app.sessions import Session

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.get("/login")
@router.get("/github/login")
async def login(request: Request):
    """Begin signing in with GitHub."""
    if settings.github_oauth_enabled:
        return await oauth.github.authorize_redirect(request, settings.github_redirect_url)
    if settings.dev_login and settings.github_token:
        who, _scopes = await whoami(settings.github_token)
        await sign_in(request, Session(login=who, token=settings.github_token, name=who))
        return RedirectResponse(url=settings.frontend_url)
    raise HTTPException(status_code=404, detail="GitHub login not configured")


@router.get("/github/callback")
async def github_callback(request: Request):
    if not settings.github_oauth_enabled:
        raise HTTPException(status_code=404, detail="GitHub login not configured")
    token = await oauth.github.authorize_access_token(request)
    profile = (await oauth.github.get("user", token=token)).json()
    person = Session(
        login=profile["login"],
        token=token["access_token"],
        name=profile.get("name") or profile["login"],
        email=profile.get("email"),
        avatar_url=profile.get("avatar_url"),
    )

    # Started from the phone? Hand the result back through the App Link. The
    # app keeps its own token and reads git itself, so it needs no session.
    challenge = request.session.pop(ANDROID_CHALLENGE_KEY, None)
    if challenge:
        code = offer_handoff(challenge, person.token, person.login)
        return RedirectResponse(
            url=f"{settings.frontend_url}{ANDROID_RETURN_PATH}?code={code}"
        )

    await sign_in(request, person)
    return RedirectResponse(url=settings.frontend_url)


# ---- Android app sign-in ----
#
# The phone has no client secret and cannot be given one: whatever ships in the
# APK ships to everybody. GitHub's device flow is the usual answer to that, but
# it means typing an eight-character code into a page that refuses a paste,
# which on the device doing the signing in is a poor trade.
#
# So the server, which does hold the secret, runs the ordinary redirect flow on
# the app's behalf and hands the result back over an Android App Link. The link
# carries a one-time code, never the token, and redeeming that code needs a
# secret the app generated and never transmitted — it sends only the SHA-256 up
# front. An App Link some other app managed to claim therefore gets nothing.

ANDROID_CHALLENGE_KEY = "android_challenge"
ANDROID_RETURN_PATH = "/api/auth/android/return"
ANDROID_HANDOFF_SECONDS = 600.0
MAX_HANDOFFS = 1000


@dataclass
class _Handoff:
    """A finished sign-in waiting for the phone to collect it. Held in memory:
    losing one to a restart costs a second tap."""

    challenge: str
    token: str = field(repr=False)
    login: str
    expires: float


_handoffs: dict[str, _Handoff] = {}


def offer_handoff(challenge: str, token: str, login: str) -> str:
    now = time.monotonic()
    for code in [c for c, h in _handoffs.items() if h.expires < now]:
        del _handoffs[code]
    while len(_handoffs) >= MAX_HANDOFFS:
        del _handoffs[next(iter(_handoffs))]
    code = secrets.token_urlsafe(32)
    _handoffs[code] = _Handoff(challenge, token, login, now + ANDROID_HANDOFF_SECONDS)
    return code


def _sha256_b64url(value: str) -> str:
    digest = hashlib.sha256(value.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


@router.get("/android/start")
async def android_start(request: Request, challenge: str):
    """Begin a sign-in for the Android app. `challenge` is SHA-256 of its secret."""
    if not settings.github_oauth_enabled:
        raise HTTPException(status_code=404, detail="GitHub login not configured")
    if not 16 <= len(challenge) <= 64 or not challenge.replace("-", "").replace(
        "_", ""
    ).isalnum():
        raise HTTPException(status_code=400, detail="Malformed challenge")
    # Ride the browser session through the redirect, the way the state parameter
    # already does. Nothing here is worth keeping until the callback knows whether
    # the sign-in succeeded at all.
    request.session[ANDROID_CHALLENGE_KEY] = challenge
    return await oauth.github.authorize_redirect(request, settings.github_redirect_url)


@router.get("/android/return", response_class=HTMLResponse)
async def android_return() -> HTMLResponse:
    """Where the browser lands, and where the App Link takes over.

    Only ever seen when the link was not claimed — an install Android has not
    verified yet, or a browser on a machine without the app — so it says what
    happened rather than showing a blank page.
    """
    return HTMLResponse(
        """<!doctype html>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Signed in</title>
<body style="font-family: system-ui, sans-serif; background:#0f172a; color:#e2e8f0;
             display:grid; place-items:center; height:100vh; margin:0; text-align:center">
  <main style="max-width:24rem; padding:1.5rem">
    <h1 style="font-size:1.25rem">Signed in to GitHub</h1>
    <p style="color:#94a3b8; font-size:0.9rem">
      If IdeaBRD did not open by itself, switch back to it — it is waiting.
      You can close this tab.
    </p>
  </main>
</body>"""
    )


@router.post("/android/exchange")
async def android_exchange(request: Request):
    """Trade the one-time code, plus the app's secret, for the GitHub token."""
    body = await request.json()
    code = str(body.get("code") or "")
    verifier = str(body.get("verifier") or "")
    if not code or not verifier:
        raise HTTPException(status_code=400, detail="code and verifier are required")

    # Spent on presentation, whatever happens next: a wrong verifier must not
    # get a second attempt against the same code.
    handoff = _handoffs.pop(code, None)
    if handoff is None:
        raise HTTPException(status_code=404, detail="No such sign-in")
    if handoff.expires < time.monotonic():
        raise HTTPException(status_code=410, detail="That sign-in expired")
    if not secrets.compare_digest(_sha256_b64url(verifier), handoff.challenge):
        raise HTTPException(status_code=403, detail="That sign-in was not yours")
    return {"token": handoff.token, "login": handoff.login}


# ---- Session ----


@router.get("/providers")
async def providers():
    """Which sign-in methods are available (for the UI). Public."""
    return {
        "github": settings.github_oauth_enabled,
        "dev": settings.dev_login and not settings.github_oauth_enabled,
    }


@router.post("/logout")
async def logout(request: Request):
    # The board choice stays in the cookie: it is where to look next time.
    sessions.drop(request.session.pop(SESSION_KEY, None))
    return {"ok": True}


@router.get("/me", response_model=UserOut)
async def me(s: Session = Depends(current_session)):
    return UserOut(
        login=s.login,
        email=s.email or f"{s.login}@users.noreply.github.com",
        name=s.name,
        avatar_url=s.avatar_url,
    )

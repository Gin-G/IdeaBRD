from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration, loaded from environment variables (or a .env file)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Session cookie signing secret
    session_secret: str = "dev-insecure-session-secret-change-me"
    cookie_secure: bool = False

    # The board this server is for, as "owner/name". Its owner gets it without
    # choosing, and their public page can be read when they aren't signed in.
    # Optional: without it, "<login>/ideabrd-board" is tried at sign-in.
    board_repo: str = ""

    # Local development only: sign everyone in as whoever GITHUB_TOKEN belongs
    # to. Has to be asked for by name. Inferring it from a missing OAuth app
    # would turn a lost secret into an open door.
    dev_login: bool = False

    # Where to send the browser after a successful login (the SPA origin)
    frontend_url: str = "http://localhost:5173"

    # A token of the server's own. Only used for board_repo's public page while
    # its owner isn't signed in, and for dev_login.
    github_token: str = ""
    github_api_base: str = "https://api.github.com"

    # Shared secret for the GitHub webhook receiver. Empty disables the
    # endpoint outright: an unsigned writer into people's boards is not
    # something to leave running because a value was forgotten.
    github_webhook_secret: str = ""

    # GitHub OAuth app (user login + per-user repo access)
    github_client_id: str = ""
    github_client_secret: str = ""
    github_redirect_url: str = "http://localhost:8000/api/auth/github/callback"
    # read:org only lists the organisations a board could be created in; a
    # token granted before it was asked for keeps working, minus that list.
    github_scope: str = "read:user user:email repo read:org"

    @property
    def github_oauth_enabled(self) -> bool:
        return bool(self.github_client_id and self.github_client_secret)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()

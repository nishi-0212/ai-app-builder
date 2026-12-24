""""Connect GitHub": the person signs in on GitHub and allows this app, once.

Flow (GitHub's OAuth web flow):
  1. ``authorize_url``: a link to GitHub's "Authorize" page. ``state`` is a signed, 10-minute token naming the person
     and the page to come back to, so a callback can't be forged or replayed for someone else.
  2. GitHub sends the browser back to ``/api/github/oauth/callback?code=...&state=...``.
  3. ``finish``: the code is exchanged for an access token (with the app's client secret, server side only), the
     GitHub user name is read, and the token is stored ENCRYPTED with the person's account.

The token is used only when the person sends changes (a new branch and a pull request, after they confirm) or
imports one of their private repositories. It is never returned by the API, logged, or given to the AI.
"""

from __future__ import annotations

import logging
import secrets
from urllib.parse import urlencode

import httpx

from app.core.exceptions import AuthenticationError, BadRequestError
from app.core.security import create_link_token, decode_link_token
from app.models._common import utcnow
from app.models.user import User
from app.services.github.github_api import USER_AGENT

logger = logging.getLogger(__name__)

STATE_PURPOSE = "github_connect"
DEFAULT_RETURN = "/settings/github"


def safe_return(path: str | None) -> str:
    """Only a page of this app ("/..."), never another site ("//evil.example", "https://...")."""
    if not path or not path.startswith("/") or path.startswith("//") or "\\" in path or "\n" in path:
        return DEFAULT_RETURN
    return path[:300]


class GitHubAccounts:
    def __init__(self, github) -> None:  # app.state.github (GitHubService)
        self.github = github
        self.settings = github.settings
        self.db = github.db

    @property
    def enabled(self) -> bool:
        return self.settings.github_oauth_enabled

    def _require(self) -> None:
        if not self.enabled:
            raise BadRequestError("Connecting a GitHub account is not set up on this server yet.")

    # ---- 1. the link to GitHub -----------------------------------------------------------------
    def authorize_url(self, user_id: int, secret: str, return_to: str | None) -> str:
        self._require()
        state = create_link_token(user_id, STATE_PURPOSE, secret, self.settings, minutes=10,
                                  back=safe_return(return_to), nonce=secrets.token_urlsafe(8))
        query = urlencode({"client_id": self.settings.github_oauth_client_id, "scope": self.settings.github_oauth_scope,
                           "state": state, "allow_signup": "true"})
        return f"{self.settings.github_oauth_base_url.rstrip('/')}/login/oauth/authorize?{query}"

    # ---- 2./3. back from GitHub ----------------------------------------------------------------
    async def finish(self, code: str, state: str, secret: str) -> tuple[int, str, str]:
        """Returns (user id, page to go back to, GitHub user name). Raises a plain-worded error otherwise."""
        self._require()
        try:
            claims = decode_link_token(state, STATE_PURPOSE, secret, self.settings)
        except AuthenticationError:
            raise BadRequestError("The GitHub sign-in took too long or was not started here. Please try again.") from None
        user_id, back = int(claims["sub"]), safe_return(claims.get("back"))
        token = await self._exchange(code)
        status, me = await self.github.api.call("GET", "/user", token)
        if status != 200 or not isinstance(me, dict) or not me.get("login"):
            raise BadRequestError("GitHub did not let us read your account. Please try again.")
        with self.db.session() as session:
            user = session.get(User, user_id)
            if user is None:
                raise BadRequestError("Your account was not found. Please sign in again.")
            user.github_login = str(me["login"])[:100]
            user.github_token = self.github.cipher.encrypt(token)
            user.github_connected_at = utcnow()
        logger.info("User %s connected GitHub account %s", user_id, me["login"])
        return user_id, back, str(me["login"])

    async def _exchange(self, code: str) -> str:
        url = f"{self.settings.github_oauth_base_url.rstrip('/')}/login/oauth/access_token"
        body = {"client_id": self.settings.github_oauth_client_id,
                "client_secret": self.settings.github_oauth_client_secret.get_secret_value(), "code": code}
        try:
            async with httpx.AsyncClient(transport=self.github.api.transport,
                                         timeout=self.settings.github_api_timeout_seconds) as client:
                response = await client.post(url, data=body, headers={"Accept": "application/json",
                                                                     "User-Agent": USER_AGENT})
            data = response.json()
        except (httpx.HTTPError, ValueError):
            raise BadRequestError("GitHub could not be reached. Please try again in a minute.") from None
        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:  # e.g. "bad_verification_code": the code was used already or is too old
            logger.warning("GitHub refused the sign-in code: %s", (data or {}).get("error") if isinstance(data, dict) else "?")
            raise BadRequestError("GitHub did not accept the sign-in. Please try again.")
        return str(token)

    # ---- using and forgetting it ---------------------------------------------------------------
    def token_for(self, user_id: int) -> str | None:
        with self.db.session() as session:
            user = session.get(User, user_id)
            encrypted = user.github_token if user is not None else None
        if not encrypted:
            return None
        try:
            return self.github.cipher.decrypt(encrypted)
        except Exception:  # noqa: BLE001 - the server's key changed: the person connects again
            return None

    def status(self, user: User) -> dict:
        return {"available": self.enabled, "connected": bool(user.github_token), "login": user.github_login,
                "connected_at": user.github_connected_at}

    async def disconnect(self, user_id: int) -> None:
        token = self.token_for(user_id)
        with self.db.session() as session:
            user = session.get(User, user_id)
            if user is not None:
                user.github_login = user.github_token = user.github_connected_at = None
        if token and self.enabled:  # also withdraw the permission on GitHub; if that fails, the token is forgotten here
            url = (f"{self.settings.github_api_base_url.rstrip('/')}/applications/"
                   f"{self.settings.github_oauth_client_id}/grant")
            try:
                async with httpx.AsyncClient(transport=self.github.api.transport,
                                             timeout=self.settings.github_api_timeout_seconds) as client:
                    await client.request("DELETE", url, json={"access_token": token},
                                         auth=(self.settings.github_oauth_client_id,
                                               self.settings.github_oauth_client_secret.get_secret_value()),
                                         headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT})
            except httpx.HTTPError:
                logger.info("Could not withdraw the GitHub permission; the token was deleted here")

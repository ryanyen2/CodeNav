"""The hub's calls to GitHub: the OAuth web flow, whose short-lived user token is held only
to read the login, and the collaborator-permission check, which needs push access and so
runs with the maintainer's token, never the visitor's. Configuration comes from the
environment (docs/serve-deployment.md, GitHub auth)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlencode

_DEFAULT_API = "https://api.github.com"
_DEFAULT_WEB = "https://github.com"
_OAUTH_SCOPE = "read:user"  # only the login is needed; no repo scope for the visitor


@dataclass(frozen=True)
class GithubAuthConfig:
    client_id: str
    client_secret: str
    token: str          # maintainer/installation token for the permission check
    owner: str
    repo: str
    api_base: str = _DEFAULT_API
    web_base: str = _DEFAULT_WEB

    @classmethod
    def from_env(cls) -> "GithubAuthConfig | None":
        """The config from the environment, or None when hub auth is not fully configured."""
        env = os.environ
        client_id = (env.get("CODOC_GITHUB_CLIENT_ID") or "").strip()
        client_secret = (env.get("CODOC_GITHUB_CLIENT_SECRET") or "").strip()
        token = (env.get("CODOC_GITHUB_TOKEN") or "").strip()
        repo_slug = (env.get("CODOC_SERVE_REPO") or "").strip()
        if not (client_id and client_secret and token and "/" in repo_slug):
            return None
        owner, _, repo = repo_slug.partition("/")
        if not (owner and repo):
            return None
        return cls(
            client_id=client_id,
            client_secret=client_secret,
            token=token,
            owner=owner,
            repo=repo,
            api_base=(env.get("CODOC_GITHUB_API") or _DEFAULT_API).rstrip("/"),
            web_base=(env.get("CODOC_GITHUB_WEB") or _DEFAULT_WEB).rstrip("/"),
        )


class GithubOAuth:
    """The visitor's OAuth flow: authorize URL, code, short-lived user token, login."""

    def __init__(self, config: GithubAuthConfig):
        self.config = config

    def authorize_url(self, *, state: str, redirect_uri: str) -> str:
        query = urlencode({
            "client_id": self.config.client_id,
            "redirect_uri": redirect_uri,
            "scope": _OAUTH_SCOPE,
            "state": state,
            "allow_signup": "false",
        })
        return f"{self.config.web_base}/login/oauth/authorize?{query}"

    def exchange_code(self, code: str, *, redirect_uri: str) -> str | None:
        url = f"{self.config.web_base}/login/oauth/access_token"
        data = {
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
        }
        try:
            status, payload = _httpx_post(url, data, {"Accept": "application/json"})
        except Exception:  # noqa: BLE001 (a network failure denies by default)
            return None
        if status != 200 or not isinstance(payload, dict):
            return None
        token = payload.get("access_token")      # a bad code is {"error": …} with HTTP 200
        return token if isinstance(token, str) and token else None

    def fetch_login(self, user_token: str) -> str | None:
        url = f"{self.config.api_base}/user"
        try:
            status, payload = _httpx_get(url, _bearer(user_token))
        except Exception:  # noqa: BLE001
            return None
        if status != 200 or not isinstance(payload, dict):
            return None
        login = payload.get("login")
        return login if isinstance(login, str) and login else None


class GithubCollaboratorResolver:
    """``auth.CollaboratorResolver`` on the maintainer's token, never a visitor's; any failure denies."""

    def __init__(self, config: GithubAuthConfig):
        self.config = config

    def permission(self, login: str) -> str | None:
        if not login:
            return None
        url = (f"{self.config.api_base}/repos/{self.config.owner}/{self.config.repo}"
               f"/collaborators/{login}/permission")
        try:
            status, payload = _httpx_get(url, _bearer(self.config.token))
        except Exception:  # noqa: BLE001 (deny by default on any failure)
            return None
        if status != 200 or not isinstance(payload, dict):
            return None  # 404 = not a collaborator; 403 = our token lacks push access
        perm = payload.get("permission")
        return perm if isinstance(perm, str) and perm else None


def build_auth_context(config: GithubAuthConfig):
    from codoc.serve.auth import AuthContext, SessionStore

    return AuthContext(store=SessionStore(), resolver=GithubCollaboratorResolver(config), oauth=GithubOAuth(config))


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def _httpx_get(url: str, headers: dict) -> "tuple[int, object]":
    import httpx

    resp = httpx.get(url, headers=headers, timeout=10.0, follow_redirects=False)
    return resp.status_code, _json_or_none(resp)


def _httpx_post(url: str, data: dict, headers: dict) -> "tuple[int, object]":
    import httpx

    resp = httpx.post(url, data=data, headers=headers, timeout=10.0, follow_redirects=False)
    return resp.status_code, _json_or_none(resp)


def _json_or_none(resp) -> object:
    try:
        return resp.json()
    except Exception:  # noqa: BLE001 (non-JSON body)
        return None

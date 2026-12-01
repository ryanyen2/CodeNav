"""Sessions and roles for the hub. A visitor's collaborator permission on the served
repository is their role in the ``Roles`` table:

    admin / write / maintain   → maintainer   (trunk, verdicts, hand-offs)
    read / triage              → suggest      (plans of their own)
    not a collaborator         → none         (denied)

``none`` is recorded on revocation and denied by the applier as well as at the door: it is
no role, and treating it as "everyone else" would make a recorded removal grant what a
contributor has. The permission check uses the maintainer's token, never the visitor's,
and the browser holds only an opaque cookie."""
from __future__ import annotations

import logging
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

COOKIE_NAME = "codoc_session"
DEFAULT_TTL_SECONDS = 8 * 3600
# A sign-in lasts a working day; without a re-check a removed collaborator keeps their role until it ends.
DEFAULT_RECHECK_SECONDS = 600.0
MAINTAINER, SUGGEST, NONE = "maintainer", "suggest", "none"

_WRITE = frozenset({"admin", "write", "maintain"})
_READ = frozenset({"read", "triage"})


def role_for_permission(permission: str | None) -> str:
    p = (permission or "").strip().lower()
    return MAINTAINER if p in _WRITE else SUGGEST if p in _READ else NONE


class CollaboratorResolver(Protocol):
    def permission(self, login: str) -> str | None: ...


def authorize(login: str | None, resolver: CollaboratorResolver) -> str:
    """Deny by default: no login, no collaborator, no answer → ``none``."""
    return role_for_permission(resolver.permission(login)) if login else NONE


@dataclass
class Session:
    sid: str
    login: str
    role: str
    created_at: float
    checked_at: float = 0.0        # when the role was last re-asked of GitHub


@dataclass
class SessionStore:
    """Server-side sessions keyed by the cookie value, in memory: one hub process owns the repo."""
    ttl_seconds: float = DEFAULT_TTL_SECONDS
    clock: Callable[[], float] = time.time
    _sessions: dict[str, Session] = field(default_factory=dict)

    def create(self, login: str, role: str) -> Session:
        now = self.clock()
        s = Session(secrets.token_urlsafe(32), login, role, now, now)
        self._sessions[s.sid] = s
        return s

    def get(self, sid: str | None) -> Session | None:
        s = self._sessions.get(sid or "")
        if s is None:
            return None
        if self.clock() - s.created_at > self.ttl_seconds:
            self._sessions.pop(s.sid, None)
            return None
        return s

    def delete(self, sid: str | None) -> None:
        self._sessions.pop(sid or "", None)


@dataclass
class AuthContext:
    store: SessionStore
    resolver: CollaboratorResolver | None = None
    oauth: object | None = None           # github_auth.GithubOAuth in deployment
    recheck_seconds: float = DEFAULT_RECHECK_SECONDS

    def session(self, sid: str | None, codoc_dir: str | Path | None = None) -> Session | None:
        """The cookie's session, its role re-asked of GitHub on a cadence so a revocation reaches an open tab.

        Each re-check also records the role in ``config.json``: the session gates the routes,
        the roles table gates the applier, and a demotion must reach both."""
        s = self.store.get(sid)
        if s is None:
            return None
        now = self.store.clock()
        if self.resolver is None or now - s.checked_at < self.recheck_seconds:
            return s
        s.checked_at = now
        role = authorize(s.login, self.resolver)
        if codoc_dir is not None:
            record_role(codoc_dir, s.login, role)
        if role == NONE:
            self.store.delete(s.sid)
            return None
        s.role = role
        return s


def record_role(codoc_dir: str | Path, login: str, role: str) -> None:
    """Record a login's role in the tracked ``config.json``, so every clone applies their ops alike.

    Keyed by ``inbox.hub_actor``, never a bare ``human:<login>``, so no login can name the
    maintainer. A config that does not parse is left alone (writing over it would lose its
    other settings); the session's next re-check records the role once it parses."""
    from codoc.workspace.config import ConfigUnreadable, read_config, write_config
    from codoc.workspace.inbox import hub_actor
    roles = dict(read_config(codoc_dir).get("roles") or {})
    if roles.get(hub_actor(login)) == role:
        return                       # a tracked file: signing in is not a change
    roles[hub_actor(login)] = role
    try:
        write_config(codoc_dir, roles=roles)
    except ConfigUnreadable as e:
        logging.getLogger(__name__).warning("%s's role (%s) is not recorded: %s", login, role, e)

"""Transient per-session channel state shared by the connection panel and the worker factory.

Nothing here is persisted: the chosen channel kind picks the backend the composition root
builds for a session, and a TLS key password is consumed by exactly one backend open so
an automatic reconnect pauses with the translated password reason.
"""

from __future__ import annotations

from collections.abc import Callable

from protobench.application.connection_profiles import Retry
from protobench.domain.devices import ChannelKind


class ChannelKindBook:
    """Which channel kind a session opens; Serial when the panel never chose one."""

    def __init__(self) -> None:
        self._policies: dict[str, Retry] = {}
        self._kinds: dict[str, ChannelKind] = {}

    def set(self, session_id: str, kind: ChannelKind) -> None:
        self._kinds[session_id] = kind

    def get(self, session_id: str) -> ChannelKind:
        return self._kinds.get(session_id, ChannelKind.SERIAL)

    def policy(self, session_id: str) -> Retry | None:
        return self._policies.get(session_id)

    def set_policy(self, session_id: str, retry: Retry) -> None:
        self._policies[session_id] = retry

    def forget(self, session_id: str) -> None:
        self._policies.pop(session_id, None)
        self._kinds.pop(session_id, None)


class TlsPasswordBook:
    """One-shot TLS key passwords: taken by the next backend open, never stored or logged."""

    def __init__(self) -> None:
        self._passwords: dict[str, str] = {}

    def set(self, session_id: str, password: str | None) -> None:
        if password:
            self._passwords[session_id] = password
        else:
            self._passwords.pop(session_id, None)

    def take(self, session_id: str) -> str | None:
        return self._passwords.pop(session_id, None)

    def clear(self, session_id: str) -> None:
        self._passwords.pop(session_id, None)

    def provider(self, session_id: str) -> Callable[[], str | None]:
        """A callable for the backend; each call consumes the password exactly once."""

        def take() -> str | None:
            return self.take(session_id)

        return take

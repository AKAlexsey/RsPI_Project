"""The control lease (contract §4.2): one controlling client at a time, a token, a TTL that every lease command renews.

No threads, no sleeping: the clock is injected (`time.monotonic` by default) and expiry is noticed lazily. The service calls `poll()`
once per tick. Expiry and release are **events** (safety rule 4: hold once); `poll()` returns them, oldest first, each only once.
Errors are the `swarm.bus` classes, so `CommandServer` turns them into contract replies.
"""

from __future__ import annotations

import math
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from swarm.bus import BadArg, LeaseHeld, LeaseRequired

TTL_MIN_S = 0.2
TTL_MAX_S = 2.0

EXPIRED = "expired"
RELEASED = "released"


@dataclass(frozen=True)
class LeaseEvent:
    kind: str       # EXPIRED | RELEASED
    client: str


class Lease:
    def __init__(self, default_ttl_s: float = 1.0, clock: Callable[[], float] = time.monotonic) -> None:
        self._default_ttl_s = default_ttl_s
        self._clock = clock
        self._token: str | None = None
        self._client = ""
        self._ttl_s = 0.0
        self._expires_at = 0.0
        self._events: list[LeaseEvent] = []

    def _expire(self) -> None:
        if self._token is not None and self._clock() >= self._expires_at:
            self._events.append(LeaseEvent(EXPIRED, self._client))
            self._token = None

    def _clear(self, kind: str) -> None:
        self._events.append(LeaseEvent(kind, self._client))
        self._token = None

    def _held_by(self) -> LeaseHeld:
        return LeaseHeld(msg=f"lease held by {self._client}", details={"held_by": self._client})

    def acquire(self, client: Any, ttl_s: Any = None) -> dict[str, Any]:
        """A new lease -> `{"lease": token, "ttl_s": x}`. `lease_held` while one is held, also for the same client name."""
        if not isinstance(client, str) or not client.strip():
            raise BadArg(msg="client must be a non-empty string")
        if ttl_s is None:
            ttl = self._default_ttl_s
        elif isinstance(ttl_s, bool) or not isinstance(ttl_s, (int, float)) or not math.isfinite(ttl_s) \
                or not TTL_MIN_S <= ttl_s <= TTL_MAX_S:
            raise BadArg(msg=f"ttl_s must be a number in {TTL_MIN_S:g}..{TTL_MAX_S:g}")
        else:
            ttl = float(ttl_s)
        self._expire()
        if self._token is not None:
            raise self._held_by()
        self._token, self._client, self._ttl_s = secrets.token_hex(8), client, ttl
        self._expires_at = self._clock() + ttl
        return {"lease": self._token, "ttl_s": ttl}

    def check(self, token: Any) -> None:
        """Every lease command calls this first: it validates the token and renews the lease."""
        self._expire()
        if self._token is None:
            raise LeaseRequired(msg="no lease; acquire one first")
        if not isinstance(token, str) or not secrets.compare_digest(token, self._token):
            raise self._held_by()
        self._expires_at = self._clock() + self._ttl_s

    def renew(self, token: Any) -> dict[str, float]:
        self.check(token)
        return {"expires_in_s": self._ttl_s}

    def release(self, token: Any) -> None:
        self.check(token)
        self._clear(RELEASED)

    def poll(self) -> list[LeaseEvent]:
        """Expired and released leases since the last call (each once)."""
        self._expire()
        events, self._events = self._events, []
        return events

    def status(self) -> dict[str, Any] | None:
        """The `lease` field of `fc.status`."""
        self._expire()
        if self._token is None:
            return None
        return {"client": self._client, "expires_in_s": max(0.0, self._expires_at - self._clock())}

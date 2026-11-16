"""Failed sign-in throttling, per account and per client address.

In memory: correct for the single server process this application runs as. Behind several
workers or servers, move the counters to a shared store (Redis) with the same interface.
"""
import threading
import time
from collections import defaultdict, deque


class LoginLimiter:
    def __init__(self):
        self._failures: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _trim(self, key: str, window: int, at: float) -> deque:
        q = self._failures[key]
        while q and q[0] <= at - window:
            q.popleft()
        return q

    def retry_after(self, limits: dict[str, int], window: int) -> int:
        """Seconds until another attempt is allowed for any of these keys (0 = allowed now)."""
        at = time.monotonic()
        wait = 0
        with self._lock:
            for key, limit in limits.items():
                q = self._trim(key, window, at)
                if len(q) >= limit:
                    wait = max(wait, int(q[len(q) - limit] + window - at) + 1)
        return wait

    def failed(self, *keys: str) -> None:
        at = time.monotonic()
        with self._lock:
            for key in keys:
                self._failures[key].append(at)

    def clear(self, *keys: str) -> None:
        with self._lock:
            for key in keys:
                self._failures.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()


login_limiter = LoginLimiter()

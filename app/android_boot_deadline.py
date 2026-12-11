"""Host-local boot deadlines; expiration requires confirmed shutdown before slot reuse."""
import time
from threading import Lock
import math


class AndroidBootDeadline:
    def __init__(self, timeout_seconds: float = 300, clock=time.monotonic):
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("Boot timeout must be positive and finite")
        self.timeout_seconds = timeout_seconds
        self.clock = clock
        self._entries: dict[str, tuple[str, float]] = {}
        self._lock = Lock()

    def begin(self, instance_id: str, lease_token: str) -> None:
        if not instance_id.strip() or not lease_token.strip():
            raise ValueError("Instance and lease identifiers required")
        with self._lock:
            existing = self._entries.get(instance_id)
            if existing:
                if existing[0] != lease_token:
                    raise RuntimeError("Another startup is already tracked")
                return
            self._entries[instance_id] = (lease_token, self.clock())

    def status(self, instance_id: str, lease_token: str) -> str:
        with self._lock:
            entry = self._entries.get(instance_id)
            if entry is None or entry[0] != lease_token:
                return "untracked"
            return ("boot_timeout" if self.clock() - entry[1] >= self.timeout_seconds
                    else "boot_pending")

    def finish(self, instance_id: str, lease_token: str) -> bool:
        """Call only after confirmed boot or confirmed guest shutdown."""
        with self._lock:
            entry = self._entries.get(instance_id)
            if entry is None or entry[0] != lease_token:
                return False
            del self._entries[instance_id]
            return True

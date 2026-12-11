"""Optional host-local capture admission control for remote screen polling."""
import threading
import time
from contextlib import contextmanager


class AndroidCaptureBudget:
    def __init__(self, max_concurrent: int = 2, min_interval: float = 2.0,
                 clock=time.monotonic):
        if max_concurrent < 1 or min_interval <= 0:
            raise ValueError("Capture limits must be positive")
        self.max_concurrent = max_concurrent
        self.min_interval = min_interval
        self.clock = clock
        self._lock = threading.Lock()
        self._active: set[str] = set()
        self._last: dict[str, float] = {}

    @contextmanager
    def reserve(self, instance_id: str):
        """Yield an admission decision; callers must skip capture when denied."""
        if not instance_id.strip():
            raise ValueError("Instance identifier required")
        with self._lock:
            now = self.clock()
            self._last = {k: v for k, v in self._last.items()
                          if now - v < self.min_interval}
            allowed = (instance_id not in self._active
                       and len(self._active) < self.max_concurrent
                       and instance_id not in self._last)
            if allowed:
                self._active.add(instance_id)
                self._last[instance_id] = now
        try:
            yield allowed
        finally:
            if allowed:
                with self._lock:
                    self._active.discard(instance_id)
                    self._last[instance_id] = self.clock()

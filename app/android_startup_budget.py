"""Host-local startup reservations; retain until boot or confirmed shutdown."""
from threading import Lock


class AndroidStartupBudget:
    def __init__(self, max_starting: int = 2):
        if type(max_starting) is not int or max_starting < 1:
            raise ValueError("Startup limit must be a positive integer")
        self.max_starting = max_starting
        self._starting: dict[str, str] = {}
        self._lock = Lock()

    def reserve(self, instance_id: str, lease_token: str) -> bool:
        if not instance_id.strip() or not lease_token.strip():
            raise ValueError("Instance and lease identifiers required")
        with self._lock:
            if instance_id in self._starting:
                return False
            if len(self._starting) >= self.max_starting:
                return False
            self._starting[instance_id] = lease_token
            return True

    def release(self, instance_id: str, lease_token: str) -> bool:
        """Call after confirmed boot or shutdown, never merely on timeout."""
        with self._lock:
            if self._starting.get(instance_id) != lease_token:
                return False
            if instance_id not in self._starting:
                return False
            del self._starting[instance_id]
            return True

    def count(self) -> int:
        with self._lock:
            return len(self._starting)

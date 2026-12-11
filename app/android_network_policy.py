"""Network assignment policy only; does not establish or verify a VPN."""
from threading import RLock


class AndroidNetworkPolicy:
    def __init__(self):
        self._active: dict[str, tuple[str, str]] = {}
        self._lock = RLock()

    def bind(self, instance_id: str, lease_token: str, profile_id: str) -> str:
        if not all(isinstance(v, str) and v.strip()
                   for v in (instance_id, lease_token, profile_id)):
            raise ValueError("Instance, lease and network profile are required")
        with self._lock:
            existing = self._active.get(instance_id)
            if existing is not None and existing != (lease_token, profile_id):
                raise RuntimeError("Network assignment cannot change during an active session")
            self._active[instance_id] = (lease_token, profile_id)
            return profile_id

    def release(self, instance_id: str, lease_token: str) -> bool:
        """Caller must first confirm guest shutdown and network teardown."""
        with self._lock:
            existing = self._active.get(instance_id)
            if existing is None or existing[0] != lease_token:
                return False
            del self._active[instance_id]
            return True

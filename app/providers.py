"""Provider-neutral Android environment lifecycle contracts.

Real provider adapters must implement this interface using the provider's
documented API. The built-in simulated adapter is for tests/development only:
it never creates a real Android environment and must never be counted as
runtime capacity.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class ProviderError(RuntimeError):
    """Base error raised by an Android hosting provider."""


class ProviderNotConfigured(ProviderError):
    """Raised when no real provider has been configured."""


@dataclass(frozen=True)
class ProviderCapabilities:
    persistent_instances: bool
    start_stop: bool
    snapshots: bool
    maximum_instances: int | None = None


@dataclass(frozen=True)
class ProviderInstance:
    provider: str
    external_id: str
    state: str
    region: str | None = None
    endpoint: str | None = None
    simulated: bool = False


class AndroidProvider(Protocol):
    """Minimal lifecycle API required by Monkey Bot.

    Provider credentials belong in a secret manager/environment, never in
    the account registry or provider resource table.
    """

    name: str
    capabilities: ProviderCapabilities

    def provision(
        self, *, name: str, region: str | None = None, instance_id: str | None = None
    ) -> ProviderInstance:
        """Create one persistent Android environment with a stable optional owner ID."""
        ...

    def start(self, external_id: str) -> ProviderInstance:
        """Start a previously provisioned environment."""
        ...

    def stop(self, external_id: str) -> ProviderInstance:
        """Stop an environment without deleting its persistent data."""
        ...

    def get_instance(self, external_id: str) -> ProviderInstance:
        """Read provider-side lifecycle state."""
        ...


class AndroidControlProvider(Protocol):
    """Optional UI-control surface for a provider-hosted Android runtime."""

    def tap(self, external_id: str, x: int, y: int) -> None:
        ...

    def swipe(
        self, external_id: str, x1: int, y1: int, x2: int, y2: int,
        duration_ms: int = 400,
    ) -> None:
        ...

    def press_key(self, external_id: str, keycode: int) -> None:
        ...

    def type_text(self, external_id: str, value: str) -> None:
        ...

    def launch_app(self, external_id: str, package_name: str) -> None:
        ...

    def screenshot(self, external_id: str) -> bytes:
        ...

    def display_metrics(self, external_id: str) -> dict[str, int]:
        """Return validated Android width, height, and density DPI."""
        ...


class ProviderRegistry:
    """Explicit registry; no provider is silently selected by default."""

    def __init__(self) -> None:
        self._providers: dict[str, AndroidProvider] = {}

    def register(self, provider: AndroidProvider) -> None:
        key = provider.name.strip().lower()
        if not key:
            raise ValueError("Provider name must not be blank")
        if key in self._providers:
            raise ValueError(f"Provider '{key}' is already registered")
        self._providers[key] = provider

    def get(self, name: str) -> AndroidProvider:
        key = name.strip().lower()
        try:
            return self._providers[key]
        except KeyError as exc:
            raise ProviderNotConfigured(
                f"Android provider '{key}' is not configured"
            ) from exc

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._providers))


class SimulatedAndroidProvider:
    """In-memory fake for tests only; never represents real Android capacity."""

    name = "simulated"
    capabilities = ProviderCapabilities(
        persistent_instances=False,
        start_stop=True,
        snapshots=False,
        maximum_instances=0,
    )

    def __init__(self) -> None:
        self._instances: dict[str, ProviderInstance] = {}
        self._next_id = 1

    def provision(
        self, *, name: str, region: str | None = None, instance_id: str | None = None
    ) -> ProviderInstance:
        if not name.strip():
            raise ValueError("Instance name must not be blank")
        external_id = f"sim-{self._next_id:04d}"
        self._next_id += 1
        instance = ProviderInstance(
            provider=self.name, external_id=external_id, state="stopped",
            region=region, simulated=True,
        )
        self._instances[external_id] = instance
        return instance

    def start(self, external_id: str) -> ProviderInstance:
        return self._set_state(external_id, "running")

    def stop(self, external_id: str) -> ProviderInstance:
        return self._set_state(external_id, "stopped")

    def get_instance(self, external_id: str) -> ProviderInstance:
        try:
            return self._instances[external_id]
        except KeyError as exc:
            raise ProviderError(f"Unknown simulated instance '{external_id}'") from exc

    def _set_state(self, external_id: str, state: str) -> ProviderInstance:
        current = self.get_instance(external_id)
        updated = ProviderInstance(
            provider=current.provider, external_id=current.external_id,
            state=state, region=current.region, endpoint=None, simulated=True,
        )
        self._instances[external_id] = updated
        return updated

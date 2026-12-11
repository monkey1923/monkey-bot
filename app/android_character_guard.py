"""Character identity decision layer; observations must come from trusted game readers."""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class CharacterIdentity:
    account_id: str
    character_id: str
    state: int


@dataclass(frozen=True)
class CharacterObservation:
    instance_id: str
    session_id: str
    identity: CharacterIdentity
    observed_at: float


def character_readiness(instance_id: str, session_id: str,
                        expected: CharacterIdentity,
                        observation: CharacterObservation | None,
                        now: float, max_age: float = 10.0) -> str:
    if not instance_id.strip() or not session_id.strip():
        raise ValueError("Instance and session identifiers required")
    if not expected.account_id.strip() or not expected.character_id.strip() or expected.state <= 0:
        raise ValueError("Complete expected character identity required")
    if not math.isfinite(now) or not math.isfinite(max_age) or max_age <= 0:
        raise ValueError("Invalid observation timing")
    if observation is None:
        return "character_unverified"
    if (observation.instance_id, observation.session_id) != (instance_id, session_id):
        return "session_mismatch"
    age = now - observation.observed_at
    if not math.isfinite(age) or not 0 <= age <= max_age:
        return "character_observation_stale"
    if observation.identity != expected:
        return "character_mismatch"
    return "character_verified"

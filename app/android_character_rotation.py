"""Pure rotation planner; caller persists verified completion and enforces deadlines."""
from dataclasses import dataclass
from datetime import datetime, timezone
from .android_character_selection import CharacterSelection


@dataclass(frozen=True)
class CharacterRotation:
    session_minutes: int = 15

    def __post_init__(self):
        if type(self.session_minutes) is not int or self.session_minutes < 1:
            raise ValueError("Session duration must be a positive integer")

    def order(self, selection: CharacterSelection, discovered_ids: list[str],
              completed_at: dict[str, datetime], now: datetime) -> tuple[str, ...]:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("Timezone-aware current time required")
        today = now.astimezone(timezone.utc).date()
        eligible = selection.rotation_order(discovered_ids)
        def key(character_id):
            previous = completed_at.get(character_id)
            if previous is None:
                return (0, float("-inf"))
            if previous.tzinfo is None or previous.utcoffset() is None:
                raise ValueError("Timezone-aware completion required")
            if previous > now:
                raise ValueError("Completion cannot be in the future")
            return (int(previous.astimezone(timezone.utc).date() == today),
                    previous.timestamp())
        return tuple(sorted(eligible, key=key))

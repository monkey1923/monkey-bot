"""Account character selection policy, independent of host runtime capacity."""
from dataclasses import dataclass


@dataclass(frozen=True)
class CharacterSelection:
    creation_target: int | None = None
    selected_ids: tuple[str, ...] | None = None
    priority_ids: tuple[str, ...] = ()

    def __post_init__(self):
        if self.creation_target is not None and (
            type(self.creation_target) is not int or self.creation_target < 0
        ):
            raise ValueError("Creation target must be a nonnegative integer or None")
        for ids in (self.selected_ids, self.priority_ids):
            if ids is not None and (any(not isinstance(i, str) or not i.strip() for i in ids)
                                    or len(set(ids)) != len(ids)):
                raise ValueError("Character identifiers must be unique and nonempty")

    def remaining_to_create(self, existing_count: int) -> int:
        if type(existing_count) is not int or existing_count < 0:
            raise ValueError("Invalid existing character count")
        # None disables automatic creation, rather than creating endlessly.
        return max(0, self.creation_target - existing_count) if self.creation_target is not None else 0

    def rotation_order(self, discovered_ids: list[str]) -> tuple[str, ...]:
        available = dict.fromkeys(discovered_ids)
        selected = set(self.selected_ids) if self.selected_ids is not None else None
        eligible = {i for i in available if selected is None or i in selected}
        ordered = dict.fromkeys(i for i in self.priority_ids if i in eligible)
        ordered.update(dict.fromkeys(i for i in available if i in eligible))
        return tuple(ordered)

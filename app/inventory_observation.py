"""Fail-closed bridge from an observed Bag screen to parsed inventory."""

from __future__ import annotations

from dataclasses import dataclass

from .inventory_reader import InventorySnapshot, parse_inventory_ocr
from .screen_observer import AndroidScreenObserver


class InventoryScreenError(RuntimeError):
    """Raised when the current screen cannot be verified as an Ant Legion Bag."""


@dataclass(frozen=True)
class InventoryObservation:
    instance_id: str
    captured_at: str
    screen_id: str
    snapshot: InventorySnapshot


class InventoryObservationService:
    """Capture and parse inventory only after the Bag screen is positively matched.

    This service is read-only: it never taps item rows or presses Use.
    """

    def __init__(self, observer: AndroidScreenObserver) -> None:
        self.observer = observer

    def capture(self, instance_id: str) -> InventoryObservation:
        observed = self.observer.observe(instance_id)
        match = observed.match
        if match is None or not (
            match.screen_id == "bag" or match.screen_id.startswith("bag.")
        ):
            actual = match.screen_id if match is not None else "unrecognized"
            raise InventoryScreenError(
                f"Refusing inventory parse: expected Bag screen, observed {actual}"
            )
        snapshot = parse_inventory_ocr(observed.text)
        return InventoryObservation(
            instance_id=observed.instance_id,
            captured_at=observed.captured_at,
            screen_id=match.screen_id,
            snapshot=snapshot,
        )

"""Fresh, explicit tile-map evidence required before collection reservations.

This parser deliberately recognizes only a narrow, structured OCR convention.
Unrecognized or ambiguous map rows remain unknown and cannot authorize marches.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Mapping


TileStatus = Literal["clear", "occupied", "incoming", "unknown"]


@dataclass(frozen=True)
class TileEvidence:
    tile_id: str
    status: TileStatus
    evidence: str


@dataclass(frozen=True)
class TileMapObservation:
    state_id: str
    instance_id: str
    captured_at: str
    tiles: Mapping[str, TileEvidence]


_TILE_ROW = re.compile(
    r"^TILE\s+([A-Za-z0-9_-]+)\s+(CLEAR|OCCUPIED|INCOMING|UNKNOWN)\s*$",
    re.IGNORECASE,
)


def parse_tile_map_ocr(
    text: str, *, state_id: str, instance_id: str, captured_at: str,
) -> TileMapObservation:
    """Parse explicit TILE <id> <status> rows; ambiguous rows become unknown."""
    if not isinstance(text, str):
        raise TypeError("OCR text must be a string")
    if not state_id.strip() or not instance_id.strip():
        raise ValueError("state_id and instance_id are required")
    parsed: dict[str, TileEvidence] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        match = _TILE_ROW.fullmatch(line)
        if not match:
            # Ignore unrelated UI text; do not guess tile identity or status.
            continue
        tile_id, raw_status = match.groups()
        status = raw_status.lower()
        previous = parsed.get(tile_id)
        if previous is not None:
            # Duplicate OCR rows are ambiguous even if they agree: do not let
            # a later, possibly misread CLEAR row overwrite unsafe evidence.
            parsed[tile_id] = TileEvidence(
                tile_id, "unknown",
                f"Conflicting or duplicate map rows: {previous.evidence} | {line}",
            )
            continue
        parsed[tile_id] = TileEvidence(tile_id, status, line)
    return TileMapObservation(state_id.strip(), instance_id.strip(),
                              captured_at, parsed)


def tile_is_safely_clear(
    observation: TileMapObservation, tile_id: str, *,
    now: datetime | None = None, max_age_seconds: int = 5,
) -> tuple[bool, str]:
    """Require a recent, explicit CLEAR result; incoming marches are unsafe."""
    if max_age_seconds < 1:
        raise ValueError("max_age_seconds must be positive")
    try:
        captured = datetime.fromisoformat(observation.captured_at)
        if captured.tzinfo is None:
            raise ValueError("timezone required")
        current = now or datetime.now(timezone.utc)
        age = (current - captured).total_seconds()
    except (TypeError, ValueError):
        return False, "Map observation timestamp is invalid."
    if age < -1 or age > max_age_seconds:
        return False, "Map observation is stale or from the future."
    evidence = observation.tiles.get(tile_id)
    if evidence is None:
        return False, "Tile was not positively identified in the map observation."
    if evidence.status != "clear":
        return False, f"Tile status is {evidence.status}; collection dispatch blocked."
    return True, "Fresh explicit clear-tile evidence."

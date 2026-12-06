"""Read-only parsing of Ant Legion Bag OCR text.

Counts are per-item observations, not persistent inventory truth. Parsing is
conservative: unknown labels and malformed counts are retained as warnings.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .inventory_catalog import InventoryItemRule, find_inventory_rule


_COUNT = re.compile(r"^(?P<label>.+?)\s+(?:x\s*)?(?P<count>[0-9][0-9,]*)$", re.IGNORECASE)


@dataclass(frozen=True)
class ObservedInventoryItem:
    label: str
    count: int | None
    rule: InventoryItemRule | None


@dataclass(frozen=True)
class InventorySnapshot:
    items: tuple[ObservedInventoryItem, ...]
    warnings: tuple[str, ...]
    source_screen: str = "bag"


def parse_inventory_ocr(text: str) -> InventorySnapshot:
    """Parse visible item rows such as 'Food x1,000 4,002' without tapping."""
    items: list[ObservedInventoryItem] = []
    warnings: list[str] = []
    seen: set[str] = set()
    for raw in text.splitlines():
        line = " ".join(raw.strip().split())
        if not line:
            continue
        match = _COUNT.match(line)
        if not match:
            # Ignore known tab/footer labels; flag lines that resemble item rows.
            if re.search(r"\b(x\s*[0-9]|Owned\s+[0-9])", line, re.IGNORECASE):
                warnings.append(f"Could not parse inventory row: {line[:100]}")
            continue
        label = match.group("label").strip()
        normalized = label.casefold()
        if normalized in seen:
            warnings.append(f"Duplicate inventory label: {label}")
            continue
        seen.add(normalized)
        count = int(match.group("count").replace(",", ""))
        if count < 0:
            warnings.append(f"Negative inventory count: {label}")
            continue
        items.append(ObservedInventoryItem(label, count, find_inventory_rule(label)))
        if find_inventory_rule(label) is None:
            warnings.append(f"Unknown inventory item: {label}")
    return InventorySnapshot(tuple(items), tuple(warnings))

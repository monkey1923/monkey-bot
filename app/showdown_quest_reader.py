"""Conservative OCR text parser for explicitly delimited Showdown quest cards.

No card coordinates or fuzzy quest-name mappings are inferred. OCR must expose
all required labels in a card block; otherwise the card is retained as review.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .showdown_policy import ShowdownQuest


@dataclass(frozen=True)
class ParsedQuestCard:
    quest: ShowdownQuest
    recognition_status: str
    warnings: tuple[str, ...]


_CARD_FIELDS = {
    "quest": re.compile(r"^quest\s*:\s*(.+?)\s*$", re.IGNORECASE),
    "points": re.compile(r"^points?\s*:\s*([0-9][0-9,]*)\s*(?:pts?)?\s*$", re.IGNORECASE),
    "type": re.compile(r"^type\s*:\s*([a-z_]+)\s*$", re.IGNORECASE),
    "required": re.compile(r"^required\s*:\s*([0-9][0-9,]*)\s*$", re.IGNORECASE),
    "available": re.compile(r"^available\s*:\s*([0-9][0-9,]*)\s*$", re.IGNORECASE),
}


def parse_showdown_quest_cards(ocr_text: str) -> tuple[ParsedQuestCard, ...]:
    """Parse blank-line-separated, explicitly labelled quest-card OCR blocks.

    This is an intentionally strict intermediate format. Raw game OCR that
    does not contain these explicit labels is not silently guessed.
    """
    cards: list[ParsedQuestCard] = []
    for index, block in enumerate(re.split(r"\n\s*\n", ocr_text.strip())):
        if not block.strip():
            continue
        fields: dict[str, str] = {}
        warnings: list[str] = []
        for raw in block.splitlines():
            line = " ".join(raw.strip().split())
            if not line:
                continue
            matched = False
            for key, pattern in _CARD_FIELDS.items():
                match = pattern.fullmatch(line)
                if match:
                    if key in fields:
                        warnings.append(f"duplicate {key} field")
                    else:
                        fields[key] = match.group(1)
                    matched = True
                    break
            if not matched:
                warnings.append(f"unrecognized OCR line: {line[:80]}")

        label = fields.get("quest", "")
        kind = fields.get("type", "unknown")
        points = int(fields["points"].replace(",", "")) if "points" in fields else None
        required = int(fields["required"].replace(",", "")) if "required" in fields else None
        available = int(fields["available"].replace(",", "")) if "available" in fields else None
        if not label:
            warnings.append("quest label missing")
        if points is None:
            warnings.append("quest points missing")
        if kind == "unknown":
            warnings.append("quest type missing")

        quest = ShowdownQuest(
            quest_id=f"ocr-card-{index + 1}",
            label=label,
            points=points,
            kind=kind,
            required_amount=required,
            observed_amount=available,
        )
        cards.append(ParsedQuestCard(
            quest=quest,
            recognition_status="recognized" if not warnings else "needs_review",
            warnings=tuple(warnings),
        ))
    return tuple(cards)

"""Parse verified screen-local OCR fields; never authorize taps from raw OCR alone."""
import re

INVENTORY_TABS = ("Resource & Speed", "War", "Treasure", "Misc", "Recently Obtained")
UPGRADE_BOX_NAME = "Optional Upgrade Box"
MATERIAL_NAMES = {kind: f"T1 {kind.title()} Upgrade Material"
                  for kind in ("gear", "gene", "cell", "totem")}

def normalize(text):
    return " ".join(text.casefold().split())

def parse_integer(text):
    text = text.strip()
    if not re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", text):
        return None
    return int(text.replace(",", ""))

def parse_progress(text):
    parts = text.split("/")
    if len(parts) != 2:
        return None
    current, required = map(parse_integer, parts)
    if current is None or required is None or required <= 0:
        return None
    return current, required

def parse_duration_minutes(text):
    """Parse complete day/hour/minute tally, not percentages or partial OCR."""
    text = normalize(text)
    match = re.fullmatch(r"(?:(\d+)\s*d\s*)?(?:(\d+)\s*h\s*)?(?:(\d+)\s*m)?", text)
    if not match or not any(x is not None for x in match.groups()):
        return None
    days, hours, minutes = (int(x or 0) for x in match.groups())
    return days * 1440 + hours * 60 + minutes

def classify_quest(title):
    """Exact normalized labels only; unknown labels require further calibration."""
    name = normalize(title)
    aliases = {
        "get specialized ant shards": "specialized_ant_shards",
        "train soldiers": "training",
        "heal soldiers": "heal_soldiers",
        "merchant exchange": "merchant_exchange",
        "random quest": "random",
        "consume diamonds": "consume_diamonds",
    }
    for resource in ("food", "leaf", "water", "fungus"):
        aliases[f"transport {resource}"] = f"transport_{resource}"
        aliases[f"collect {resource}"] = f"collect_{resource}"
    return aliases.get(name)

def read_personal_points(*, section_label, points_text, identity_verified):
    """Caller must isolate My Rank row and verify current nest identity."""
    if identity_verified is not True or normalize(section_label) != "my rank":
        return None
    return parse_integer(points_text)

def read_box(*, tab, item_name, color, quantity_text, yield_text):
    from .showdown_policy import BOX_COLORS, UpgradeBox
    if normalize(tab) != "treasure" or normalize(item_name) != normalize(UPGRADE_BOX_NAME):
        return None
    color = normalize(color)
    quantity, unit_yield = map(parse_integer, (quantity_text, yield_text))
    if color not in BOX_COLORS or quantity is None or unit_yield is None or unit_yield <= 0:
        return None
    return UpgradeBox(color, quantity, unit_yield)

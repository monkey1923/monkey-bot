"""Configuration contract for the dashboard and scheduler."""
from dataclasses import asdict
from .showdown_controller import Settings

def parse_settings(payload):
    if not isinstance(payload, dict):
        raise ValueError("Showdown settings must be an object")
    if set(payload) - {"quests_enabled", "rewards_enabled", "target"}:
        raise ValueError("Unknown Showdown setting")
    for field in ("quests_enabled", "rewards_enabled"):
        if field in payload and type(payload[field]) is not bool:
            raise ValueError(f"{field} must be boolean")
    return Settings(**payload)

def dashboard_settings(settings):
    return asdict(settings)

def dashboard_fields():
    return (
        {"key": "quests_enabled", "label": "Showdown", "type": "boolean", "default": False},
        {"key": "rewards_enabled", "label": "Showdown Rewards", "type": "boolean", "default": False},
        {"key": "target", "label": "Points per nest", "type": "integer", "default": 2400, "min": 1},
    )

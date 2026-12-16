from app.showdown_recognition import classify_quest, read_box, read_personal_points, parse_progress
from app.showdown_policy import APPROVED

def test_transport_is_not_collection():
    for resource in ("food", "leaf", "water", "fungus"):
        assert classify_quest("Transport " + resource) in APPROVED
        assert classify_quest("Collect " + resource) not in APPROVED
    for title in ("Spend Diamond", "Heal Soldiers", "Merchant Exchange", "Random Quest", "unknown"):
        assert classify_quest(title) not in APPROVED

def test_live_box_quantity_and_yield():
    args = dict(tab="Treasure", item_name="Optional Upgrade Box", color="purple")
    box = read_box(**args, quantity_text="0", yield_text="100")
    assert box.quantity == 0
    assert read_box(**args, quantity_text="?", yield_text="100") is None
    assert read_box(**args, quantity_text="3", yield_text="0") is None

def test_personal_points_and_progress():
    assert read_personal_points(section_label="My Rank", points_text="1,683", identity_verified=True) == 1683
    assert read_personal_points(section_label="My Rank", points_text="1,683", identity_verified=False) is None
    assert parse_progress("1,012,000 / 1,000,000") == (1012000, 1000000)
    assert parse_progress("100 / ?") is None

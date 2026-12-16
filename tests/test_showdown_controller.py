from app.showdown_controller import ShowdownController, Settings
from app.showdown_state import NestKey, ShowdownStore
from app.showdown_reservations import QuestReservations
from app.showdown_policy import Quest
from app.showdown_workflow import Action

def test_next_quest_after_restart(tmp_path):
    path = tmp_path / "sd.db"
    key = NestKey("owner", "nest-a", "event-a")
    scope = dict(state="426", alliance="THC", event=key.event)
    store = ShowdownStore(path)
    reservations = QuestReservations(path)
    assert reservations.reserve(**scope, quest="first", nest=key.nest, board_verified=True)
    store.checkpoint_submission(key, "first", 0, 240)
    controller = ShowdownController(ShowdownStore(path), QuestReservations(path))
    args = dict(key=key, state="426", alliance="THC", settings=Settings(quests_enabled=True),
                identity_verified=True, elapsed_hours=10, event_ended=False,
                rewards_available=False, attempts=9, alliance_points=240,
                quests=[Quest("second", "training", 240, True, True, 1)])
    assert controller.plan(**args, personal_points=0).action is Action.VERIFY_POINTS
    assert reservations.reserved_ids(**scope) == {"first"}
    controller.plan(**args, personal_points=240)
    assert store.load(key)["pending"] is not None
    assert reservations.reserved_ids(**scope) == {"first"}
    decision = controller.plan(**args, personal_points=240, active_slot_verified=True)
    assert decision.action is Action.ACCEPT
    assert decision.quest_id == "second"
    assert store.load(key)["pending"] is None
    assert store.load(key)["points"] == 240
    assert not reservations.reserved_ids(**scope)
    assert reservations.reserve(**scope, quest="second", nest=key.nest, board_verified=True)

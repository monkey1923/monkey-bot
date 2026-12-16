from app.showdown_state import NestKey, ShowdownStore
from app.showdown_reservations import QuestReservations
from app.showdown_workflow import next_action, Action, ActiveQuest, PendingSubmission
from app.showdown_policy import Phase

def test_persistent_nest_isolation(tmp_path):
    path = tmp_path / "showdown.db"
    a = NestKey("owner", "nest-a", "event-1")
    b = NestKey("owner", "nest-b", "event-1")
    store = ShowdownStore(path)
    store.observe_points(a, 120)
    store.checkpoint_submission(a, "quest", 120, 240)
    store = ShowdownStore(path)
    assert store.load(a)["pending"] == ("quest", 120, 240)
    assert store.load(b)["points"] is None
    assert not store.confirm_submission(a, 359, True)
    assert not store.confirm_submission(a, 360, False)
    assert store.confirm_submission(a, 360, True)
    assert store.load(a)["points"] == 360
    assert store.load(a)["pending"] is None
    store.record_reward(a, 1, verified_claimed=True)
    assert ShowdownStore(path).load(a)["claimed_phases"] == (1,)
    assert store.load(b)["claimed_phases"] == ()

def test_shared_board_reservations(tmp_path):
    path = tmp_path / "showdown.db"
    first = QuestReservations(path)
    second = QuestReservations(path)
    scope = dict(state="426", alliance="THC", event="event-1")
    token = first.reserve(**scope, quest="q1", nest="a", board_verified=True)
    assert token
    assert second.reserve(**scope, quest="q1", nest="b", board_verified=True) is None
    assert second.reserve(**scope, quest="q2", nest="a", board_verified=True) is None
    assert not second.release(**scope, quest="q1", token=token, outcome_verified=False)
    assert second.release(**scope, quest="q1", token=token, outcome_verified=True)
    assert second.reserve(**scope, quest="q1", nest="b", board_verified=True)

def test_workflow_recovery():
    args = dict(identity_verified=True, phase=Phase.QUESTS, enabled=True,
                personal_points=120, attempts=1)
    active = ActiveQuest("q1", "training", 120, True, True)
    assert next_action(**args, active=active).action is Action.SUBMIT
    pending = PendingSubmission("q1", 120, 120)
    assert next_action(**args, active=active, pending=pending).action is Action.VERIFY_POINTS
    assert next_action(**{**args, "identity_verified": False}, active=active).action is Action.REVIEW

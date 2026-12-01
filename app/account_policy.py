"""Per-account staged Queen progression and nest progress; planning/tracking only."""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .database import connect

router = APIRouter()
UPGRADE_STAGES = (15, 24, 37, 40)
DEFAULT_POLICY = {
    "daily_enabled": True, "collect_enabled": True, "train_enabled": True,
    "upgrade_enabled": False, "target_nest_count": 48,
    "target_queen_level": 15, "priority": 3,
}


class AccountPolicyUpdate(BaseModel):
    daily_enabled: bool = True
    collect_enabled: bool = True
    train_enabled: bool = True
    upgrade_enabled: bool = False
    target_nest_count: Literal[48] = 48
    target_queen_level: Literal[15] = 15
    priority: int = Field(default=3, ge=1, le=5)


class NestProgressUpdate(BaseModel):
    queen_level: int = Field(ge=1, le=99)


class StageAdvanceRequest(BaseModel):
    # Required for the Q15 -> Q24 transition, after the user has moved the
    # account's nests to their designated states.
    confirm_state_move: bool = False


def _progress(db, account_id: str, target_level: int):
    rows = db.execute(
        "SELECT nest_number,queen_level,updated_at FROM account_nest_progress "
        "WHERE account_id=? ORDER BY nest_number", (account_id,)
    ).fetchall()
    completed = sum(1 for row in rows if row["queen_level"] >= target_level)
    return {
        "tracked_nests": len(rows), "completed_nests": completed,
        "remaining_nests": max(0, 48 - completed), "target_nests": 48,
        "target_queen_level": target_level,
        "complete": len(rows) == 48 and completed == 48,
        "nests": [dict(row) for row in rows],
    }


def _policy_state(db, account_id: str):
    row = db.execute(
        "SELECT daily_enabled,collect_enabled,train_enabled,upgrade_enabled,"
        "target_nest_count,target_queen_level,upgrade_stage,upgrade_locked,"
        "state_move_confirmed_at,priority FROM account_policies WHERE account_id=?",
        (account_id,)
    ).fetchone()
    values = DEFAULT_POLICY.copy() if row is None else {
        k: bool(row[k]) if k.endswith("_enabled") else row[k]
        for k in DEFAULT_POLICY
    }
    stage = 15 if row is None else row["upgrade_stage"]
    # Report the active milestone, not the original Q15 bootstrap value.
    values["target_queen_level"] = stage
    locked = False if row is None else bool(row["upgrade_locked"])
    progress = _progress(db, account_id, stage)
    return values, stage, locked, row, progress


def _response(account_id, values, stage, locked, row, progress):
    return {
        "account_id": account_id, **values, "configured": row is not None,
        "upgrade_stage": stage,
        "upgrade_stages": list(UPGRADE_STAGES),
        "upgrade_locked": locked,
        "state_move_confirmed": bool(row and row["state_move_confirmed_at"]),
        "upgrade_complete": bool(locked or (stage == 40 and progress["complete"])),
        "upgrades_should_run": bool(values["upgrade_enabled"] and not locked and not progress["complete"]),
        "progress": {k: v for k, v in progress.items() if k != "nests"},
    }


@router.get("/api/accounts/{account_id}/policy")
def get_account_policy(account_id: str):
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        values, stage, locked, row, progress = _policy_state(db, account_id)
    return _response(account_id, values, stage, locked, row, progress)


@router.put("/api/accounts/{account_id}/policy")
def put_account_policy(account_id: str, payload: AccountPolicyUpdate):
    values = payload.model_dump()
    timestamp = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        existing = db.execute(
            "SELECT upgrade_locked FROM account_policies WHERE account_id=?", (account_id,)
        ).fetchone()
        if existing and existing["upgrade_locked"] and values["upgrade_enabled"]:
            # Q40 completion is a terminal state; the policy cannot re-enable upgrades.
            values["upgrade_enabled"] = False
        db.execute(
            """INSERT INTO account_policies
               (account_id,daily_enabled,collect_enabled,train_enabled,upgrade_enabled,
                target_nest_count,target_queen_level,priority)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(account_id) DO UPDATE SET
               daily_enabled=excluded.daily_enabled, collect_enabled=excluded.collect_enabled,
               train_enabled=excluded.train_enabled, upgrade_enabled=excluded.upgrade_enabled,
               target_nest_count=excluded.target_nest_count,
               target_queen_level=excluded.target_queen_level, priority=excluded.priority""",
            (account_id, int(values["daily_enabled"]), int(values["collect_enabled"]),
             int(values["train_enabled"]), int(values["upgrade_enabled"]), 48, 15, values["priority"]),
        )
        for slot in range(1, 49):
            db.execute(
                "INSERT OR IGNORE INTO account_nest_progress(account_id,nest_number,queen_level,updated_at) "
                "VALUES(?,?,1,?)", (account_id, slot, timestamp)
            )
        state = _policy_state(db, account_id)
    return _response(account_id, *state)


@router.get("/api/accounts/{account_id}/nest-progress")
def get_nest_progress(account_id: str):
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        _, stage, locked, _, progress = _policy_state(db, account_id)
    return {"account_id": account_id, "upgrade_stage": stage,
            "upgrade_locked": locked, **progress}


@router.put("/api/accounts/{account_id}/nest-progress/{nest_number}")
def update_nest_progress(account_id: str, nest_number: int, payload: NestProgressUpdate):
    if nest_number < 1 or nest_number > 48:
        raise HTTPException(422, "nest_number must be between 1 and 48")
    timestamp = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        policy = db.execute(
            "SELECT upgrade_locked FROM account_policies WHERE account_id=?", (account_id,)
        ).fetchone()
        if not policy:
            raise HTTPException(409, "Save the account policy first to initialize its 48 nest slots")
        if policy["upgrade_locked"]:
            raise HTTPException(409, "Upgrades are permanently locked because all 48 nests reached Q40")
        exists = db.execute(
            "SELECT 1 FROM account_nest_progress WHERE account_id=? AND nest_number=?",
            (account_id, nest_number)
        ).fetchone()
        if not exists:
            raise HTTPException(409, "Save the account policy first to initialize its 48 nest slots")
        db.execute(
            "UPDATE account_nest_progress SET queen_level=?,updated_at=? "
            "WHERE account_id=? AND nest_number=?",
            (payload.queen_level, timestamp, account_id, nest_number)
        )
        values, stage, locked, row, progress = _policy_state(db, account_id)
        if stage == 40 and progress["complete"]:
            db.execute("UPDATE account_policies SET upgrade_locked=1,upgrade_enabled=0 WHERE account_id=?",
                       (account_id,))
            values, stage, locked, row, progress = _policy_state(db, account_id)
    return {
        "account_id": account_id, "updated_nest": nest_number,
        **_response(account_id, values, stage, locked, row, progress),
        **progress,
    }


@router.post("/api/accounts/{account_id}/advance-upgrade-stage")
def advance_upgrade_stage(account_id: str, payload: StageAdvanceRequest):
    timestamp = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        values, stage, locked, row, progress = _policy_state(db, account_id)
        if row is None:
            raise HTTPException(409, "Configure the account policy before advancing its upgrade stage")
        if locked or stage == 40:
            raise HTTPException(409, "Q40 is the final stage; upgrades are permanently locked")
        if not values["upgrade_enabled"]:
            raise HTTPException(409, "Upgrade planning is disabled for this account")
        if not progress["complete"]:
            raise HTTPException(409, f"All 48 nests must reach Q{stage} before advancing")
        if stage == 15 and not payload.confirm_state_move:
            raise HTTPException(409, "Move the nests to their designated states, then confirm_state_move=true")
        next_stage = UPGRADE_STAGES[UPGRADE_STAGES.index(stage) + 1]
        if stage == 15:
            db.execute(
                "UPDATE account_policies SET upgrade_stage=?,state_move_confirmed_at=? WHERE account_id=?",
                (next_stage, timestamp, account_id)
            )
        else:
            db.execute("UPDATE account_policies SET upgrade_stage=? WHERE account_id=?",
                       (next_stage, account_id))
        values, stage, locked, row, progress = _policy_state(db, account_id)
    return _response(account_id, values, stage, locked, row, progress)

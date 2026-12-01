"""Per-account Queen Level 15 target and nest progress; planning/tracking only."""
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .database import connect

router = APIRouter()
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


def _progress(db, account_id: str):
    rows = db.execute(
        "SELECT nest_number,queen_level,updated_at FROM account_nest_progress "
        "WHERE account_id=? ORDER BY nest_number", (account_id,)
    ).fetchall()
    completed = sum(1 for row in rows if row["queen_level"] >= 15)
    return {
        "tracked_nests": len(rows), "completed_nests": completed,
        "remaining_nests": max(0, 48 - completed), "target_nests": 48,
        "target_queen_level": 15,
        "complete": len(rows) == 48 and completed == 48,
        "nests": [dict(row) for row in rows],
    }


@router.get("/api/accounts/{account_id}/policy")
def get_account_policy(account_id: str):
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        row = db.execute(
            "SELECT daily_enabled,collect_enabled,train_enabled,upgrade_enabled,"
            "target_nest_count,target_queen_level,priority FROM account_policies WHERE account_id=?",
            (account_id,)
        ).fetchone()
        progress = _progress(db, account_id)
    values = DEFAULT_POLICY if row is None else {
        k: bool(row[k]) if k.endswith("_enabled") else row[k] for k in DEFAULT_POLICY
    }
    return {
        "account_id": account_id, **values, "configured": row is not None,
        "upgrade_complete": progress["complete"],
        "upgrades_should_run": bool(values["upgrade_enabled"] and not progress["complete"]),
        "progress": {k: v for k, v in progress.items() if k != "nests"},
    }


@router.put("/api/accounts/{account_id}/policy")
def put_account_policy(account_id: str, payload: AccountPolicyUpdate):
    values = payload.model_dump()
    timestamp = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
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
        progress = _progress(db, account_id)
    return {
        "account_id": account_id, **values, "configured": True,
        "upgrade_complete": progress["complete"],
        "upgrades_should_run": bool(values["upgrade_enabled"] and not progress["complete"]),
        "progress": {k: v for k, v in progress.items() if k != "nests"},
    }


@router.get("/api/accounts/{account_id}/nest-progress")
def get_nest_progress(account_id: str):
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        return {"account_id": account_id, **_progress(db, account_id)}


@router.put("/api/accounts/{account_id}/nest-progress/{nest_number}")
def update_nest_progress(account_id: str, nest_number: int, payload: NestProgressUpdate):
    if nest_number < 1 or nest_number > 48:
        raise HTTPException(422, "nest_number must be between 1 and 48")
    timestamp = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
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
        progress = _progress(db, account_id)
        policy = db.execute(
            "SELECT upgrade_enabled FROM account_policies WHERE account_id=?", (account_id,)
        ).fetchone()
    return {
        "account_id": account_id, "updated_nest": nest_number,
        "upgrade_complete": progress["complete"],
        "upgrades_should_run": bool(policy and policy["upgrade_enabled"] and not progress["complete"]),
        **progress,
    }

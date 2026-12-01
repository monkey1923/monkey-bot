"""Planning-only per-account activity policy; no game controls are executed here."""
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .database import connect

router = APIRouter()
DEFAULT_POLICY = {
    "daily_enabled": True,
    "collect_enabled": True,
    "train_enabled": True,
    "upgrade_enabled": False,
    "target_nest_count": 48,
    "priority": 3,
}


class AccountPolicyUpdate(BaseModel):
    daily_enabled: bool = True
    collect_enabled: bool = True
    train_enabled: bool = True
    upgrade_enabled: bool = False
    target_nest_count: int = Field(default=48, ge=1, le=48)
    priority: int = Field(default=3, ge=1, le=5)


@router.get("/api/accounts/{account_id}/policy")
def get_account_policy(account_id: str):
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        row = db.execute(
            "SELECT daily_enabled,collect_enabled,train_enabled,upgrade_enabled,target_nest_count,priority "
            "FROM account_policies WHERE account_id=?", (account_id,)
        ).fetchone()
    if row is None:
        return {"account_id": account_id, **DEFAULT_POLICY, "configured": False}
    return {"account_id": account_id, **{k: bool(row[k]) if k.endswith("_enabled") else row[k]
                                         for k in DEFAULT_POLICY}, "configured": True}


@router.put("/api/accounts/{account_id}/policy")
def put_account_policy(account_id: str, payload: AccountPolicyUpdate):
    values = payload.model_dump()
    with connect() as db:
        if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise HTTPException(404, "Account not found")
        db.execute(
            """INSERT INTO account_policies
               (account_id,daily_enabled,collect_enabled,train_enabled,upgrade_enabled,target_nest_count,priority)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(account_id) DO UPDATE SET
               daily_enabled=excluded.daily_enabled, collect_enabled=excluded.collect_enabled,
               train_enabled=excluded.train_enabled, upgrade_enabled=excluded.upgrade_enabled,
               target_nest_count=excluded.target_nest_count, priority=excluded.priority""",
            (account_id, int(values["daily_enabled"]), int(values["collect_enabled"]),
             int(values["train_enabled"]), int(values["upgrade_enabled"]),
             values["target_nest_count"], values["priority"]),
        )
    return {"account_id": account_id, **values, "configured": True}

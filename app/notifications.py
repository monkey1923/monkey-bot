"""Durable in-app notification outbox API.

This module records notifications only. A delivery worker/provider is deliberately
not enabled here, so queued notifications are never falsely reported as delivered.
"""
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .database import connect

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def enqueue_notification_record(
    db, *, event_key: str, severity: str, title: str, message: str
) -> dict:
    """Insert an event notification in the caller's transaction, idempotently."""
    current = _now()
    notification_id = str(uuid4())
    db.execute(
        """INSERT INTO notification_outbox
           (id,event_key,severity,title,message,status,attempt_count,
            available_at,created_at,updated_at)
           VALUES(?,?,?,?,?,'pending',0,?,?,?)
           ON CONFLICT(event_key) DO NOTHING""",
        (notification_id, event_key.strip(), severity, title.strip(),
         message.strip(), current, current, current),
    )
    row = db.execute(
        "SELECT * FROM notification_outbox WHERE event_key=?",
        (event_key.strip(),),
    ).fetchone()
    result = dict(row)
    result["created"] = result["id"] == notification_id
    return result


class NotificationCreate(BaseModel):
    event_key: str = Field(min_length=1, max_length=160)
    severity: str = Field(default="info", pattern="^(info|success|warning|error)$")
    title: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=2000)


@router.post("", status_code=201)
def enqueue_notification(payload: NotificationCreate):
    """Queue one idempotent in-app notification; no external delivery is attempted."""
    with connect() as db:
        result = enqueue_notification_record(
            db, event_key=payload.event_key, severity=payload.severity,
            title=payload.title, message=payload.message,
        )
    return result


@router.get("")
def list_notifications(
    status: str | None = Query(default=None, pattern="^(pending|delivered|failed)$"),
    unread_only: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
):
    filters = []
    params = []
    if status:
        filters.append("status=?")
        params.append(status)
    if unread_only:
        filters.append("read_at IS NULL")
    where = " WHERE " + " AND ".join(filters) if filters else ""
    with connect() as db:
        rows = db.execute(
            "SELECT id,event_key,severity,title,message,status,attempt_count,"
            "available_at,last_error,created_at,updated_at,delivered_at,read_at "
            "FROM notification_outbox" + where +
            " ORDER BY created_at DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
    return [dict(row) for row in rows]


@router.get("/summary")
def notification_summary():
    """Return compact queue and unread counts for dashboard badges."""
    with connect() as db:
        row = db.execute(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN read_at IS NULL THEN 1 ELSE 0 END) AS unread,
                      SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending,
                      SUM(CASE WHEN status='delivered' THEN 1 ELSE 0 END) AS delivered,
                      SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed
               FROM notification_outbox"""
        ).fetchone()
    return {key: int(row[key] or 0)
            for key in ("total", "unread", "pending", "delivered", "failed")}


@router.post("/{notification_id}/read")
def mark_notification_read(notification_id: str):
    current = _now()
    with connect() as db:
        cursor = db.execute(
            "UPDATE notification_outbox SET read_at=?,updated_at=? "
            "WHERE id=? AND read_at IS NULL",
            (current, current, notification_id),
        )
        row = db.execute(
            "SELECT id,event_key,severity,title,message,status,created_at,read_at "
            "FROM notification_outbox WHERE id=?",
            (notification_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Notification not found")
    return dict(row)

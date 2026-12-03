"""Maintenance operations for Monkey Bot."""
from datetime import datetime, timedelta, timezone

from .database import connect


def reconcile_stale_instances(stale_after_seconds: int = 300, db_path=None):
    """Mark heartbeat-managed online instances offline after a missed check-in."""
    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise ValueError("stale_after_seconds must be between 30 and 86400")

    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_after_seconds)).isoformat()
    with connect(db_path) as db:
        stale = db.execute(
            """SELECT id,name,last_seen_at FROM android_instances
               WHERE status='online' AND last_seen_at IS NOT NULL AND last_seen_at < ?
               ORDER BY name""",
            (cutoff,),
        ).fetchall()
        if stale:
            checked_at = datetime.now(timezone.utc).isoformat()
            db.executemany(
                """UPDATE android_instances SET status='offline',updated_at=?
                   WHERE id=? AND status='online' AND last_seen_at IS NOT NULL AND last_seen_at < ?""",
                [(checked_at, row["id"], cutoff) for row in stale],
            )
    return {
        "status": "ok",
        "stale_after_seconds": stale_after_seconds,
        "marked_offline": [dict(row) for row in stale],
        "count": len(stale),
    }


def scan_instance_health(stale_after_seconds: int = 300, db_path=None):
    """Queue idempotent alerts for stale host and Android-runtime heartbeats.

    Host-agent and Android-runtime signals are evaluated independently. This
    scan is deliberately observational: it never restarts or mutates instances.
    """
    from .notifications import enqueue_notification_record

    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise ValueError("stale_after_seconds must be between 30 and 86400")

    current = datetime.now(timezone.utc)
    with connect(db_path) as db:
        rows = db.execute(
            """SELECT id,name,status,last_seen_at,runtime_seen_at,
                      heartbeat_token_hash
               FROM android_instances ORDER BY name"""
        ).fetchall()
        alerts = []
        for row in rows:
            if not row["heartbeat_token_hash"]:
                continue
            for component, timestamp in (
                ("host", row["last_seen_at"]),
                ("android", row["runtime_seen_at"]),
            ):
                if not timestamp:
                    continue
                try:
                    seen = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                    if seen.tzinfo is None or seen.utcoffset() is None:
                        continue
                except ValueError:
                    continue
                age = max(0, int((current - seen.astimezone(timezone.utc)).total_seconds()))
                if age <= stale_after_seconds:
                    continue
                result = enqueue_notification_record(
                    db,
                    event_key=f"health:{row['id']}:{component}:overdue:{timestamp}",
                    severity="error" if component == "host" else "warning",
                    title=f"{component.title()} heartbeat overdue",
                    message=(
                        f"{row['name']} has not reported its {component} heartbeat "
                        f"for {age} seconds. Check the agent/runtime and network; "
                        "Monkey Bot did not restart anything."
                    ),
                )
                if result["created"]:
                    alerts.append({
                        "instance_id": row["id"],
                        "instance_name": row["name"],
                        "component": component,
                        "age_seconds": age,
                        "notification_id": result["id"],
                    })
    return {
        "status": "ok",
        "stale_after_seconds": stale_after_seconds,
        "alerts_created": len(alerts),
        "alerts": alerts,
        "note": "Manual scan only; no background schedule or restart action is enabled.",
    }

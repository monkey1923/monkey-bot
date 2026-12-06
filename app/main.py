"""Monkey Bot API for account registry and activity logging."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
from pathlib import Path
from typing import Literal
from uuid import uuid4
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
import hmac
import os
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlite3 import IntegrityError
from .database import connect, initialize_database
from .notifications import enqueue_notification_record, router as notifications_router
from .maintenance import (reconcile_stale_instances, scan_instance_health, HealthMonitorScheduler)
from .provider_api import provider_registry
from .rotation_worker import RotationWorker
from .rotation_runner import RotationWorkerScheduler
from .screen_state import ScreenStateRecognizer, load_screen_signatures
from .task_handlers import build_observation_handlers

app = FastAPI(title='Monkey Bot API', version='0.4.0')

from .provider_api import router as provider_router
from .instance_pool import InstancePoolPolicy
app.include_router(provider_router)
app.include_router(notifications_router)

@app.middleware('http')
async def require_api_token(request: Request, call_next):
    # Keep health public for uptime checks; protect all data APIs and API docs.
    # Instance heartbeats use their own per-instance credential, not the admin token.
    instance_heartbeat = (request.method == 'POST' and
        request.url.path.startswith('/api/instances/') and
        (request.url.path.endswith('/heartbeat') or
         request.url.path.endswith('/runtime-heartbeat')))
    protected = (request.url.path.startswith('/api/') and not instance_heartbeat) or request.url.path in {
        '/docs', '/redoc', '/openapi.json'
    }
    if protected:
        configured_token = os.getenv('MONKEY_BOT_API_TOKEN', '')
        if not configured_token:
            return JSONResponse(
                status_code=503,
                content={'detail': 'API authentication is not configured. Set MONKEY_BOT_API_TOKEN.'}
            )
        supplied = request.headers.get('authorization', '')
        expected = f'Bearer {configured_token}'
        if not hmac.compare_digest(supplied, expected):
            return JSONResponse(status_code=401, content={'detail': 'Missing or invalid bearer token'})
    return await call_next(request)

@app.post('/api/maintenance/health-scan')
def run_health_scan(stale_after_seconds: int = 300):
    """Manually scan host and Android-runtime heartbeats and queue alerts."""
    try:
        return scan_instance_health(stale_after_seconds=stale_after_seconds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


rotation_scheduler: RotationWorkerScheduler | None = None
health_monitor_scheduler: HealthMonitorScheduler | None = None


@app.on_event('startup')
def startup():
    global rotation_scheduler, health_monitor_scheduler
    initialize_database()
    enabled = os.getenv('MONKEY_BOT_ENABLE_ROTATION_WORKER', '').strip().lower()
    if enabled in {'1', 'true', 'yes'}:
        try:
            max_concurrent = int(os.getenv('MONKEY_BOT_ROTATION_MAX_CONCURRENT', '160'))
            interval_seconds = int(os.getenv('MONKEY_BOT_ROTATION_INTERVAL_SECONDS', '15'))
            stop_after_task = os.getenv('MONKEY_BOT_STOP_AFTER_TASK', '0').strip().lower() in {'1', 'true', 'yes'}
            handlers = {}
            observation_enabled = os.getenv(
                'MONKEY_BOT_ENABLE_DAILY_OBSERVATION_HANDLER', ''
            ).strip().lower() in {'1', 'true', 'yes'}
            if observation_enabled:
                signatures = load_screen_signatures(os.getenv('MONKEY_BOT_SCREEN_SIGNATURES', ''))
                handlers = build_observation_handlers(ScreenStateRecognizer(signatures))
            worker = RotationWorker(provider_registry, handlers=handlers,
                max_concurrent=max_concurrent, stop_after_task=stop_after_task)
            rotation_scheduler = RotationWorkerScheduler(worker, interval_seconds=interval_seconds)
            rotation_scheduler.start()
        except ValueError as exc:
            raise RuntimeError(f'Invalid rotation worker configuration: {exc}') from exc

    health_enabled = os.getenv('MONKEY_BOT_ENABLE_HEALTH_MONITOR', '').strip().lower()
    if health_enabled in {'1', 'true', 'yes'}:
        try:
            health_monitor_scheduler = HealthMonitorScheduler(
                interval_seconds=int(os.getenv('MONKEY_BOT_HEALTH_INTERVAL_SECONDS', '60')),
                stale_after_seconds=int(os.getenv('MONKEY_BOT_HEALTH_STALE_AFTER_SECONDS', '300')),
            )
        except ValueError as exc:
            raise RuntimeError(f'Invalid health monitor configuration: {exc}') from exc
        health_monitor_scheduler.start()


@app.on_event('shutdown')
def shutdown():
    global rotation_scheduler, health_monitor_scheduler
    if rotation_scheduler is not None:
        if not rotation_scheduler.stop(timeout_seconds=10):
            raise RuntimeError('Rotation worker did not stop within 10 seconds')
        rotation_scheduler = None
    if health_monitor_scheduler is not None:
        if not health_monitor_scheduler.stop(timeout_seconds=10):
            raise RuntimeError('Health monitor did not stop within 10 seconds')
        health_monitor_scheduler = None


@app.get('/api/maintenance/health-monitor')
def health_monitor_status():
    if health_monitor_scheduler is None:
        return {'enabled': False, 'running': False}
    return health_monitor_scheduler.snapshot()


@app.get('/api/rotation/worker')
def rotation_worker_status():
    if rotation_scheduler is None:
        return {'enabled': False, 'running': False, 'handlers_enabled': []}
    return rotation_scheduler.snapshot()

@app.get('/api/rotation/queue/{item_id}/observations')
def rotation_queue_observations(item_id: str):
    """Return retained screen evidence for an operator-review queue item."""
    with connect() as db:
        if not db.execute(
            'SELECT id FROM rotation_queue WHERE id=?', (item_id,)
        ).fetchone():
            raise HTTPException(404, 'Rotation queue item not found')
        rows = db.execute(
            """SELECT id,instance_id,observed_at,state,confidence,reason,evidence_json
               FROM rotation_observations WHERE queue_item_id=?
               ORDER BY observed_at DESC LIMIT 20""",
            (item_id,),
        ).fetchall()
    return {
        'queue_item_id': item_id,
        'observations': [
            {
                'id': row['id'],
                'instance_id': row['instance_id'],
                'observed_at': row['observed_at'],
                'state': row['state'],
                'confidence': row['confidence'],
                'reason': row['reason'],
                'evidence': json.loads(row['evidence_json']),
            }
            for row in rows
        ],
    }

def now():
    return datetime.now(timezone.utc).isoformat()

class AccountCreate(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    game_server: str | None = Field(default=None, max_length=80)
    account_reference: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)

class InstanceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    provider: str | None = Field(default=None, max_length=80)
    region: str | None = Field(default=None, max_length=80)

class AssignmentCreate(BaseModel):
    account_id: str
    instance_id: str


class RotationQueueCreate(BaseModel):
    account_id: str
    instance_id: str
    task_type: Literal['daily', 'upgrade', 'rally'] = 'daily'
    priority: int = Field(default=3, ge=1, le=10)
    due_at: str | None = Field(default=None, max_length=40)


class RotationQueueStatusUpdate(BaseModel):
    status: Literal['queued', 'paused', 'completed']


class ShowdownEventCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    starts_at: str = Field(min_length=20, max_length=40)
    ends_at: str = Field(min_length=20, max_length=40)


class ShowdownNestProgressItem(BaseModel):
    nest_id: str = Field(min_length=1, max_length=120)
    points: int = Field(ge=0, le=1000000)
    instance_id: str | None = None
    last_quest: str | None = Field(default=None, max_length=160)


class ShowdownNestProgressBatch(BaseModel):
    nests: list[ShowdownNestProgressItem] = Field(min_length=1, max_length=500)


class ShowdownNestProgressUpdate(BaseModel):
    points: int = Field(ge=0, le=1000000)
    instance_id: str | None = None
    last_quest: str | None = Field(default=None, max_length=160)


class RecoveryRequestCreate(BaseModel):
    instance_id: str
    reason: str = Field(min_length=3, max_length=500)


class RecoveryReview(BaseModel):
    status: Literal['approved', 'dismissed']
    reviewed_by: str = Field(min_length=1, max_length=80)


class RotationReserveRequest(BaseModel):
    max_concurrent: int = Field(default=160, ge=1, le=160)


@app.post('/api/showdown/events', status_code=status.HTTP_201_CREATED)
def create_showdown_event(payload: ShowdownEventCreate):
    """Create a seven-day Showdown tracker; R4s retain control of the quest board."""
    try:
        starts = datetime.fromisoformat(payload.starts_at.replace('Z', '+00:00'))
        ends = datetime.fromisoformat(payload.ends_at.replace('Z', '+00:00'))
    except ValueError as exc:
        raise HTTPException(422, 'Showdown timestamps must be ISO 8601') from exc
    if starts.tzinfo is None or ends.tzinfo is None or ends <= starts:
        raise HTTPException(422, 'Showdown timestamps need timezones and end after start')
    if ends - starts != timedelta(days=7):
        raise HTTPException(422, 'Showdown events must be exactly seven days long')
    event_id = str(uuid4())
    current = now()
    with connect() as db:
        db.execute(
            """INSERT INTO showdown_events
               (id,name,starts_at,ends_at,target_points,status,board_managed_by_r4,created_at,updated_at)
               VALUES(?,?,?,?,2400,'planned',1,?,?)""",
            (event_id, payload.name.strip(), starts.isoformat(), ends.isoformat(), current, current)
        )
        row = db.execute('SELECT * FROM showdown_events WHERE id=?', (event_id,)).fetchone()
        enqueue_notification_record(
            db, event_key=f"showdown:{event_id}:created", severity="success",
            title="Showdown tracker created",
            message=f"{payload.name.strip()} is ready for seven-day tracking. Target: 2,400 points per nest.",
        )
    return {**dict(row), 'board_control': 'R4-managed; Monkey Bot does not claim or clear quests'}


@app.get('/api/showdown/events')
def list_showdown_events():
    with connect() as db:
        rows = db.execute(
            """SELECT e.*,
                 COUNT(p.nest_id) AS tracked_nests,
                 SUM(CASE WHEN p.points >= e.target_points THEN 1 ELSE 0 END) AS completed_nests,
                 COALESCE(SUM(p.points),0) AS total_points
               FROM showdown_events e LEFT JOIN showdown_nest_progress p ON p.event_id=e.id
               GROUP BY e.id ORDER BY e.starts_at DESC LIMIT 30"""
        ).fetchall()
    return [dict(row) for row in rows]


@app.put('/api/showdown/events/{event_id}/nests/{nest_id}')
def update_showdown_nest_progress(
    event_id: str, nest_id: str, payload: ShowdownNestProgressUpdate
):
    """Record observed points for one nest; 2,400 points completes its target."""
    current = now()
    with connect() as db:
        event = db.execute('SELECT * FROM showdown_events WHERE id=?', (event_id,)).fetchone()
        if not event:
            raise HTTPException(404, 'Showdown event not found')
        if payload.instance_id and not db.execute(
            'SELECT id FROM android_instances WHERE id=?', (payload.instance_id,)
        ).fetchone():
            raise HTTPException(404, 'Android instance not found')
        prior = db.execute(
            'SELECT points FROM showdown_nest_progress WHERE event_id=? AND nest_id=?',
            (event_id, nest_id.strip()[:120]),
        ).fetchone()
        db.execute(
            """INSERT INTO showdown_nest_progress
               (event_id,nest_id,instance_id,points,last_quest,updated_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(event_id,nest_id) DO UPDATE SET
                 instance_id=COALESCE(excluded.instance_id,showdown_nest_progress.instance_id),
                 points=excluded.points,last_quest=excluded.last_quest,updated_at=excluded.updated_at""",
            (event_id, nest_id.strip()[:120], payload.instance_id, payload.points,
             payload.last_quest.strip() if payload.last_quest else None, current)
        )
        if payload.points >= event['target_points'] and (
            prior is None or prior['points'] < event['target_points']
        ):
            enqueue_notification_record(
                db, event_key=f"showdown:{event_id}:nest:{nest_id.strip()[:120]}:target-met",
                severity="success", title="Showdown nest target reached",
                message=f"Nest {nest_id.strip()[:120]} reached {event['target_points']:,} points.",
            )
        row = db.execute(
            """SELECT p.*,CASE WHEN p.points>=e.target_points THEN 1 ELSE 0 END AS target_met,
                      MAX(e.target_points-p.points,0) AS points_remaining
               FROM showdown_nest_progress p JOIN showdown_events e ON e.id=p.event_id
               WHERE p.event_id=? AND p.nest_id=?""",
            (event_id, nest_id.strip()[:120])
        ).fetchone()
    return dict(row)


@app.put('/api/showdown/events/{event_id}/progress/batch')
def update_showdown_progress_batch(
    event_id: str, payload: ShowdownNestProgressBatch
):
    """Record up to 500 independently observed nest results in one transaction."""
    nest_ids = [item.nest_id.strip() for item in payload.nests]
    if any(not nest_id for nest_id in nest_ids) or len(set(nest_ids)) != len(nest_ids):
        raise HTTPException(422, 'Batch nest IDs must be non-empty and unique')
    current = now()
    with connect() as db:
        event = db.execute('SELECT * FROM showdown_events WHERE id=?', (event_id,)).fetchone()
        if not event:
            raise HTTPException(404, 'Showdown event not found')
        instance_ids = {item.instance_id for item in payload.nests if item.instance_id}
        if instance_ids:
            placeholders = ','.join('?' for _ in instance_ids)
            found = {row['id'] for row in db.execute(
                f'SELECT id FROM android_instances WHERE id IN ({placeholders})',
                tuple(instance_ids),
            ).fetchall()}
            if found != instance_ids:
                raise HTTPException(404, 'One or more Android instances were not found')
        for item, nest_id in zip(payload.nests, nest_ids):
            prior = db.execute(
                'SELECT points FROM showdown_nest_progress WHERE event_id=? AND nest_id=?',
                (event_id, nest_id),
            ).fetchone()
            db.execute(
                """INSERT INTO showdown_nest_progress
                   (event_id,nest_id,instance_id,points,last_quest,updated_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(event_id,nest_id) DO UPDATE SET
                     instance_id=COALESCE(excluded.instance_id,showdown_nest_progress.instance_id),
                     points=excluded.points,last_quest=excluded.last_quest,
                     updated_at=excluded.updated_at""",
                (event_id, nest_id, item.instance_id, item.points,
                 item.last_quest.strip() if item.last_quest else None, current),
            )
            if item.points >= event['target_points'] and (
                prior is None or prior['points'] < event['target_points']
            ):
                enqueue_notification_record(
                    db, event_key=f"showdown:{event_id}:nest:{nest_id}:target-met",
                    severity="success", title="Showdown nest target reached",
                    message=f"Nest {nest_id} reached {event['target_points']:,} points.",
                )
        summary = db.execute(
            """SELECT COUNT(*) AS tracked_nests,
                      SUM(CASE WHEN points>=? THEN 1 ELSE 0 END) AS completed_nests,
                      SUM(CASE WHEN points<? THEN 1 ELSE 0 END) AS below_target_nests,
                      COALESCE(SUM(points),0) AS total_points
               FROM showdown_nest_progress WHERE event_id=?""",
            (event['target_points'], event['target_points'], event_id),
        ).fetchone()
    return {
        'updated_nests': len(payload.nests),
        'target_points_per_nest': event['target_points'],
        'summary': dict(summary),
        'note': 'Progress recording only; no quests were accepted, completed, or rewards collected.',
    }


@app.get('/api/showdown/events/{event_id}/progress')
def showdown_event_progress(event_id: str):
    with connect() as db:
        event = db.execute('SELECT * FROM showdown_events WHERE id=?', (event_id,)).fetchone()
        if not event:
            raise HTTPException(404, 'Showdown event not found')
        summary = db.execute(
            """SELECT COUNT(*) AS tracked_nests,
                      SUM(CASE WHEN points>=? THEN 1 ELSE 0 END) AS completed_nests,
                      SUM(CASE WHEN points<? THEN 1 ELSE 0 END) AS below_target_nests,
                      COALESCE(SUM(points),0) AS total_points
               FROM showdown_nest_progress WHERE event_id=?""",
            (event['target_points'], event['target_points'], event_id)
        ).fetchone()
        rows = db.execute(
            """SELECT nest_id,instance_id,points,last_quest,updated_at,
                      CASE WHEN points>=? THEN 1 ELSE 0 END AS target_met,
                      MAX(?-points,0) AS points_remaining
               FROM showdown_nest_progress WHERE event_id=?
               ORDER BY target_met ASC,points ASC,nest_id LIMIT 6000""",
            (event['target_points'], event['target_points'], event_id)
        ).fetchall()
    return {
        'event': dict(event),
        'target_points_per_nest': 2400,
        'summary': dict(summary),
        'nests': [dict(row) for row in rows],
        'board_control': 'R4-managed; Monkey Bot does not claim, clear, or collect Showdown rewards',
    }


@app.post('/api/recovery/requests', status_code=status.HTTP_201_CREATED)
def create_recovery_request(payload: RecoveryRequestCreate):
    """Queue a review request only; this endpoint never calls a provider or restarts an instance."""
    current = now()
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        instance = db.execute(
            """SELECT i.id,i.status,p.provider_name,p.provider_state,p.simulated
               FROM android_instances i
               JOIN provider_resources p ON p.instance_id=i.id
               WHERE i.id=?""", (payload.instance_id,)
        ).fetchone()
        if not instance:
            raise HTTPException(409, 'Recovery requires a registered provider resource')
        if instance['simulated']:
            raise HTTPException(409, 'Simulated provider resources cannot be recovered')
        if instance['provider_state'] not in {'running','stopped','exited','dead'}:
            raise HTTPException(409, 'Provider state is not verified for recovery review')
        existing = db.execute(
            """SELECT * FROM recovery_requests
               WHERE instance_id=? AND status IN ('pending','approved')
               ORDER BY requested_at DESC LIMIT 1""", (payload.instance_id,)
        ).fetchone()
        if existing:
            return {**dict(existing), 'duplicate': True, 'execution_started': False}
        recent = db.execute(
            """SELECT COUNT(*) FROM recovery_requests
               WHERE instance_id=? AND requested_at>=?""",
            (payload.instance_id,
             (datetime.now(timezone.utc)-timedelta(minutes=30)).isoformat())
        ).fetchone()[0]
        if recent >= 3:
            raise HTTPException(429, 'Recovery request limit reached; wait 30 minutes')
        request_id = str(uuid4())
        db.execute(
            """INSERT INTO recovery_requests
               (id,instance_id,reason,status,requested_at)
               VALUES(?,?,?,'pending',?)""",
            (request_id, payload.instance_id, payload.reason.strip(), current)
        )
        row = db.execute('SELECT * FROM recovery_requests WHERE id=?',
                         (request_id,)).fetchone()
        enqueue_notification_record(
            db, event_key=f"recovery:{request_id}:created", severity="warning",
            title="Instance recovery review requested",
            message=f"Instance {payload.instance_id}: {payload.reason.strip()}",
        )
    return {**dict(row), 'duplicate': False, 'execution_started': False}


@app.get('/api/recovery/requests')
def list_recovery_requests(status_filter: str | None = None):
    allowed = {'pending','approved','dismissed','completed'}
    if status_filter is not None and status_filter not in allowed:
        raise HTTPException(422, 'Unsupported recovery request status')
    with connect() as db:
        if status_filter:
            rows = db.execute(
                """SELECT r.*,i.name AS instance_name,p.provider_name,p.provider_state
                   FROM recovery_requests r JOIN android_instances i ON i.id=r.instance_id
                   JOIN provider_resources p ON p.instance_id=i.id
                   WHERE r.status=? ORDER BY r.requested_at DESC""",
                (status_filter,)
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT r.*,i.name AS instance_name,p.provider_name,p.provider_state
                   FROM recovery_requests r JOIN android_instances i ON i.id=r.instance_id
                   JOIN provider_resources p ON p.instance_id=i.id
                   ORDER BY r.requested_at DESC LIMIT 100"""
            ).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/instances/{instance_id}/recovery-history')
def instance_recovery_history(instance_id: str):
    """Return recovery attempts and outcomes for one registered instance."""
    with connect() as db:
        instance = db.execute(
            "SELECT id,name FROM android_instances WHERE id=?",
            (instance_id,),
        ).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        rows = db.execute(
            """SELECT id,reason,status,requested_at,reviewed_at,reviewed_by,
                      attempt_count,last_attempt_at,last_error
               FROM recovery_requests
               WHERE instance_id=?
               ORDER BY requested_at DESC""",
            (instance_id,),
        ).fetchall()
    history = [dict(row) for row in rows]
    return {
        'instance_id': instance['id'],
        'instance_name': instance['name'],
        'total_requests': len(history),
        'failed_requests': sum(1 for item in history if item['last_error']),
        'exhausted_requests': sum(
            1 for item in history
            if item['status'] == 'approved' and item['attempt_count'] >= 3
        ),
        'history': history,
    }


@app.get('/api/recovery/attention')
def recovery_attention_queue():
    """List provider-backed instances whose recovery needs operator attention."""
    with connect() as db:
        rows = db.execute(
            """SELECT r.id AS request_id,r.instance_id,i.name AS instance_name,
                      p.provider_name,p.provider_state,r.status,r.reason,
                      r.attempt_count,r.last_attempt_at,r.last_error,r.requested_at
               FROM recovery_requests r
               JOIN android_instances i ON i.id=r.instance_id
               JOIN provider_resources p ON p.instance_id=r.instance_id
               WHERE r.last_error IS NOT NULL
                  OR (r.status='approved' AND r.attempt_count>=3)
               ORDER BY
                 CASE WHEN r.status='approved' AND r.attempt_count>=3 THEN 0 ELSE 1 END,
                 COALESCE(r.last_attempt_at,r.requested_at) DESC"""
        ).fetchall()
    items = [dict(row) for row in rows]
    for item in items:
        item['attention_reasons'] = []
        if item['last_error']:
            item['attention_reasons'].append('recovery_failed')
        if item['status'] == 'approved' and item['attempt_count'] >= 3:
            item['attention_reasons'].append('retry_limit_reached')
    return {'count': len(items), 'items': items}


@app.get('/api/recovery/summary')
def recovery_history_summary():
    """Return aggregate recovery outcomes for the operations dashboard."""
    with connect() as db:
        row = db.execute(
            """SELECT
                 COUNT(*) AS total,
                 SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) AS pending,
                 SUM(CASE WHEN status='approved' THEN 1 ELSE 0 END) AS approved,
                 SUM(CASE WHEN status='dismissed' THEN 1 ELSE 0 END) AS dismissed,
                 SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) AS completed,
                 SUM(CASE WHEN last_error IS NOT NULL THEN 1 ELSE 0 END) AS failed,
                 SUM(CASE WHEN status='approved' AND attempt_count>=3 THEN 1 ELSE 0 END) AS exhausted,
                 COALESCE(SUM(attempt_count),0) AS attempts
               FROM recovery_requests"""
        ).fetchone()
    return {key: (value or 0) for key, value in dict(row).items()}


@app.patch('/api/recovery/requests/{request_id}')
def review_recovery_request(request_id: str, payload: RecoveryReview):
    current = now()
    with connect() as db:
        row = db.execute('SELECT * FROM recovery_requests WHERE id=?',
                         (request_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'Recovery request not found')
        if row['status'] != 'pending':
            raise HTTPException(409, 'Only pending recovery requests can be reviewed')
        db.execute(
            """UPDATE recovery_requests SET status=?,reviewed_at=?,reviewed_by=?
               WHERE id=? AND status='pending'""",
            (payload.status, current, payload.reviewed_by.strip(), request_id)
        )
        updated = db.execute('SELECT * FROM recovery_requests WHERE id=?',
                              (request_id,)).fetchone()
        enqueue_notification_record(
            db, event_key=f"recovery:{request_id}:reviewed:{payload.status}",
            severity="success" if payload.status == "approved" else "info",
            title="Instance recovery request reviewed",
            message=f"Recovery request for instance {row['instance_id']} was {payload.status} by {payload.reviewed_by.strip()}. No restart was executed.",
        )
    return {**dict(updated), 'execution_started': False,
            'note': 'Review recorded. Provider restart execution is not implemented.'}


@app.post('/api/rotation/queue', status_code=status.HTTP_201_CREATED)
def add_rotation_queue_item(payload: RotationQueueCreate):
    """Persist an account/instance task for a future rotation worker."""
    current = now()
    due_at = current
    if payload.due_at:
        try:
            parsed = datetime.fromisoformat(payload.due_at.replace('Z', '+00:00'))
        except ValueError as exc:
            raise HTTPException(422, 'due_at must be a valid ISO 8601 timestamp') from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise HTTPException(422, 'due_at must include a timezone')
        due_at = parsed.astimezone(timezone.utc).isoformat()
    item_id = str(uuid4())
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?',
                             (payload.account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        if account['status'] != 'active':
            raise HTTPException(409, 'Only active accounts can enter the rotation queue')
        if not db.execute('SELECT id FROM android_instances WHERE id=?',
                          (payload.instance_id,)).fetchone():
            raise HTTPException(404, 'Android instance not found')
        assignment = db.execute('''SELECT id FROM assignments
            WHERE account_id=? AND instance_id=? AND released_at IS NULL''',
            (payload.account_id, payload.instance_id)).fetchone()
        if not assignment:
            raise HTTPException(409, 'Account and instance must have an active assignment before queueing')
        try:
            db.execute('''INSERT INTO rotation_queue
                (id,account_id,instance_id,task_type,priority,status,due_at,created_at,updated_at)
                VALUES(?,?,?,?,?,'queued',?,?,?)''',
                (item_id, payload.account_id, payload.instance_id, payload.task_type,
                 payload.priority, due_at, current, current))
        except IntegrityError as exc:
            raise HTTPException(409, 'This account/instance task is already queued or reserved') from exc
        row = db.execute('''SELECT q.*,a.label AS account_label,i.name AS instance_name
            FROM rotation_queue q JOIN accounts a ON a.id=q.account_id
            JOIN android_instances i ON i.id=q.instance_id WHERE q.id=?''',
            (item_id,)).fetchone()
    return dict(row)


@app.get('/api/rotation/queue')
def list_rotation_queue(status_filter: str | None = None):
    allowed = {'queued', 'reserved', 'paused', 'completed'}
    if status_filter is not None and status_filter not in allowed:
        raise HTTPException(422, 'Unsupported queue status')
    with connect() as db:
        if status_filter:
            rows = db.execute('''SELECT q.*,a.label AS account_label,i.name AS instance_name
                FROM rotation_queue q JOIN accounts a ON a.id=q.account_id
                JOIN android_instances i ON i.id=q.instance_id
                WHERE q.status=? ORDER BY q.priority DESC,q.due_at,q.created_at''',
                (status_filter,)).fetchall()
        else:
            rows = db.execute('''SELECT q.*,a.label AS account_label,i.name AS instance_name
                FROM rotation_queue q JOIN accounts a ON a.id=q.account_id
                JOIN android_instances i ON i.id=q.instance_id
                ORDER BY CASE q.status WHEN 'reserved' THEN 0 WHEN 'queued' THEN 1
                    WHEN 'paused' THEN 2 ELSE 3 END,q.priority DESC,q.due_at''').fetchall()
    return [dict(row) for row in rows]


@app.post('/api/rotation/plan')
def generate_account_rotation_plan():
    """Queue due daily work and selected progression work from saved account plans.

    This only creates queue records; it does not perform game actions.
    """
    current = now()
    created = {'daily': 0, 'upgrade': 0}
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = db.execute(
            """SELECT a.id AS account_id,a.daily_enabled,a.nest_goal_enabled,
                      a.queen_level,a.queen_target,x.instance_id
               FROM accounts a
               JOIN assignments x ON x.account_id=a.id AND x.released_at IS NULL
               JOIN android_instances i ON i.id=x.instance_id
               WHERE a.status='active'"""
        ).fetchall()
        for row in rows:
            tasks = []
            if row['daily_enabled']:
                tasks.append(('daily', 5))
            queen_progression_due = (
                row['queen_level'] is not None
                and row['queen_level'] < row['queen_target']
            )
            if row['nest_goal_enabled'] or queen_progression_due:
                tasks.append(('upgrade', 8))
            for task_type, priority in tasks:
                cursor = db.execute(
                    """INSERT OR IGNORE INTO rotation_queue
                       (id,account_id,instance_id,task_type,priority,status,due_at,
                        reserved_at,lease_expires_at,attempt_count,last_error,created_at,updated_at)
                       SELECT ?,?,?,?,?, 'queued',?,NULL,NULL,0,NULL,?,?
                       WHERE NOT EXISTS (
                           SELECT 1 FROM rotation_queue existing
                           WHERE existing.account_id=? AND existing.instance_id=?
                             AND existing.task_type=? AND date(existing.due_at)=date(?)
                       )""",
                    (str(uuid4()), row['account_id'], row['instance_id'],
                     task_type, priority, current, current, current,
                     row['account_id'], row['instance_id'], task_type, current),
                )
                if cursor.rowcount:
                    created[task_type] += 1
    return {
        'created': created,
        'total_created': sum(created.values()),
        'message': 'Queue records created; no gameplay actions were performed.',
    }


@app.post('/api/rotation/reserve')
def reserve_rotation_batch(payload: RotationReserveRequest):
    """Reserve due queue slots atomically; this does not start Android instances."""
    current = now()
    lease_expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''UPDATE rotation_queue SET status='queued',reserved_at=NULL,
            lease_expires_at=NULL,updated_at=?
            WHERE status='reserved' AND lease_expires_at IS NOT NULL AND lease_expires_at<=?''',
            (current, current))
        reserved_count = db.execute(
            "SELECT COUNT(*) FROM rotation_queue WHERE status='reserved'").fetchone()[0]
        if reserved_count > payload.max_concurrent:
            raise HTTPException(409, 'Existing reservations exceed the requested concurrency ceiling')
        slots = payload.max_concurrent - reserved_count
        if slots:
            candidates = db.execute('''SELECT q.id FROM rotation_queue q
                JOIN accounts a ON a.id=q.account_id
                JOIN android_instances i ON i.id=q.instance_id
                JOIN assignments x ON x.account_id=q.account_id
                    AND x.instance_id=q.instance_id AND x.released_at IS NULL
                WHERE q.status='queued' AND q.due_at<=? AND a.status='active'
                    AND i.status='online'
                ORDER BY q.priority DESC,q.due_at,q.created_at LIMIT ?''',
                (current, slots)).fetchall()
            ids = [row['id'] for row in candidates]
            if ids:
                placeholders = ','.join('?' for _ in ids)
                db.execute(f'''UPDATE rotation_queue SET status='reserved',reserved_at=?,
                    lease_expires_at=?,updated_at=?
                    WHERE id IN ({placeholders}) AND status='queued' ''',
                    (current, lease_expires, current, *ids))
        rows = db.execute('''SELECT q.*,a.label AS account_label,i.name AS instance_name
            FROM rotation_queue q JOIN accounts a ON a.id=q.account_id
            JOIN android_instances i ON i.id=q.instance_id
            WHERE q.status='reserved' ORDER BY q.reserved_at,q.priority DESC''').fetchall()
    return {'max_concurrent': payload.max_concurrent, 'reserved_count': len(rows),
            'reserved': [dict(row) for row in rows],
            'execution_started': False,
            'note': 'Reservations only. No Android instance was started or stopped.'}


@app.patch('/api/rotation/queue/{item_id}')
def update_rotation_queue_item(item_id: str, payload: RotationQueueStatusUpdate):
    """Pause, requeue, or complete a reservation after an external worker handles it."""
    current = now()
    with connect() as db:
        row = db.execute('SELECT id,status FROM rotation_queue WHERE id=?',
                         (item_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'Rotation queue item not found')
        if row['status'] == 'completed':
            raise HTTPException(409, 'Completed queue items cannot be changed')
        if row['status'] not in {'queued', 'reserved', 'paused'}:
            raise HTTPException(409, 'Queue item cannot be changed from its current state')
        db.execute('''UPDATE rotation_queue SET status=?,reserved_at=NULL,
            lease_expires_at=NULL,
            attempt_count=CASE WHEN ?='queued' THEN 0 ELSE attempt_count END,
            last_error=CASE WHEN ?='queued' THEN NULL ELSE last_error END,
            due_at=CASE WHEN ?='queued' THEN ? ELSE due_at END,
            updated_at=? WHERE id=?''',
            (payload.status, payload.status, payload.status, payload.status,
             current, current, item_id))
        updated = db.execute('''SELECT q.*,a.label AS account_label,i.name AS instance_name
            FROM rotation_queue q JOIN accounts a ON a.id=q.account_id
            JOIN android_instances i ON i.id=q.instance_id WHERE q.id=?''',
            (item_id,)).fetchone()
    return dict(updated)



@app.post('/api/rotation/queue/{item_id}/heartbeat')
def renew_rotation_reservation(item_id: str):
    """Renew the 15-minute reservation lease for a live external worker."""
    current = now()
    lease_expires = (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()
    with connect() as db:
        row = db.execute('SELECT id,status FROM rotation_queue WHERE id=?',
                         (item_id,)).fetchone()
        if not row:
            raise HTTPException(404, 'Rotation queue item not found')
        if row['status'] != 'reserved':
            raise HTTPException(409, 'Only reserved queue items can renew a lease')
        db.execute('''UPDATE rotation_queue SET lease_expires_at=?,updated_at=?
            WHERE id=? AND status='reserved' ''',
            (lease_expires, current, item_id))
        updated = db.execute('SELECT id,status,reserved_at,lease_expires_at,updated_at '
                             'FROM rotation_queue WHERE id=?', (item_id,)).fetchone()
    return dict(updated)

class ActivityCreate(BaseModel):
    account_id: str
    activity_type: Literal['stamina', 'rally', 'event_points', 'upgrade', 'note']
    amount: float | None = Field(default=None, ge=0, le=1_000_000_000_000)
    details: str | None = Field(default=None, max_length=1000)
    occurred_at: str | None = Field(default=None, max_length=40)

@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'monkey-bot-api', 'version': '0.4.0'}

@app.post('/api/accounts', status_code=status.HTTP_201_CREATED)
def create_account(payload: AccountCreate):
    record = {'id': str(uuid4()), 'label': payload.label.strip(), 'game_server': payload.game_server,
              'account_reference': payload.account_reference, 'status': 'active', 'notes': payload.notes,
              'created_at': now(), 'updated_at': now()}
    if not record['label']:
        raise HTTPException(422, 'label must not be blank')
    with connect() as db:
        db.execute('''INSERT INTO accounts(id,label,game_server,account_reference,status,notes,created_at,updated_at)
                      VALUES(:id,:label,:game_server,:account_reference,:status,:notes,:created_at,:updated_at)''', record)
    return record

@app.get('/api/accounts')
def list_accounts():
    with connect() as db:
        return [dict(row) for row in db.execute('SELECT * FROM accounts ORDER BY created_at,label')]


class AccountStatusUpdate(BaseModel):
    status: Literal['active', 'paused', 'archived']


class AccountPlanUpdate(BaseModel):
    daily_enabled: bool | None = None
    nest_goal_enabled: bool | None = None
    nest_target: int | None = Field(default=None, ge=1, le=48)
    queen_level: int | None = Field(default=None, ge=1, le=40)
    queen_target: Literal[15, 24, 37, 40] | None = None


@app.patch('/api/accounts/{account_id}/plan')
def update_account_plan(account_id: str, payload: AccountPlanUpdate):
    """Configure daily coverage, optional nest building, and Queen milestones."""
    changes = payload.dict(exclude_unset=True)
    if not changes:
        raise HTTPException(422, 'At least one account plan field is required')
    allowed = {'daily_enabled', 'nest_goal_enabled', 'nest_target', 'queen_level', 'queen_target'}
    for field in {'daily_enabled', 'nest_goal_enabled', 'nest_target', 'queen_target'} & set(changes):
        if changes[field] is None:
            raise HTTPException(422, f'{field} cannot be null')
    if not set(changes).issubset(allowed):
        raise HTTPException(422, 'Unsupported account plan field')
    with connect() as db:
        if not db.execute('SELECT id FROM accounts WHERE id=?', (account_id,)).fetchone():
            raise HTTPException(404, 'Account not found')
        assignments = ','.join(f'{field}=?' for field in changes)
        values = [
            int(value) if field in {'daily_enabled', 'nest_goal_enabled'} and value is not None else value
            for field, value in changes.items()
        ]
        db.execute(
            f'UPDATE accounts SET {assignments},updated_at=? WHERE id=?',
            (*values, now(), account_id),
        )
        updated = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    return dict(updated)


@app.patch('/api/accounts/{account_id}/status')
def update_account_status(account_id: str, payload: AccountStatusUpdate):
    """Change account lifecycle status without deleting its activity history."""
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        db.execute('UPDATE accounts SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), account_id))
        updated = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances', status_code=status.HTTP_201_CREATED)
def create_instance(payload: InstanceCreate):
    record = {'id': str(uuid4()), 'name': payload.name.strip(), 'provider': payload.provider,
              'region': payload.region, 'status': 'planned', 'endpoint': None,
              'created_at': now(), 'updated_at': now()}
    if not record['name']:
        raise HTTPException(422, 'name must not be blank')
    with connect() as db:
        capacity = InstancePoolPolicy().registered_capacity
        current_count = db.execute('SELECT COUNT(*) FROM android_instances').fetchone()[0]
        if current_count >= capacity:
            raise HTTPException(409, f'Instance registry is full ({capacity} maximum)')
        db.execute('''INSERT INTO android_instances(id,name,provider,region,status,endpoint,created_at,updated_at)
                      VALUES(:id,:name,:provider,:region,:status,:endpoint,:created_at,:updated_at)''', record)
    return record

@app.get('/api/instances')
def list_instances():
    with connect() as db:
        rows = db.execute('''SELECT id,name,provider,region,status,endpoint,created_at,
            updated_at,last_seen_at FROM android_instances ORDER BY created_at,name''')
        return [dict(row) for row in rows]

class InstanceStatusUpdate(BaseModel):
    status: Literal['planned', 'provisioning', 'online', 'offline', 'error']


@app.patch('/api/instances/{instance_id}/status')
def update_instance_status(instance_id: str, payload: InstanceStatusUpdate):
    """Update the recorded lifecycle state of an Android instance."""
    with connect() as db:
        instance = db.execute('SELECT id FROM android_instances WHERE id=?', (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        db.execute('UPDATE android_instances SET status=?,updated_at=? WHERE id=?',
                   (payload.status, now(), instance_id))
        updated = db.execute('SELECT * FROM android_instances WHERE id=?', (instance_id,)).fetchone()
    return dict(updated)

@app.post('/api/instances/{instance_id}/heartbeat-token')
def issue_instance_heartbeat_token(instance_id: str):
    """Issue or rotate a one-time per-instance heartbeat credential."""
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        cursor = db.execute('''UPDATE android_instances SET heartbeat_token_hash=?,updated_at=?
            WHERE id=?''', (token_hash, now(), instance_id))
        if cursor.rowcount == 0:
            raise HTTPException(404, 'Android instance not found')
    return {'instance_id': instance_id, 'heartbeat_token': token}


@app.post('/api/instances/{instance_id}/heartbeat')
def instance_heartbeat(instance_id: str, request: Request):
    """Record a check-in using this instance's dedicated credential."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT * FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('''UPDATE android_instances SET status='online',last_seen_at=?,updated_at=?
            WHERE id=?''', (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('''SELECT id,name,provider,region,status,endpoint,created_at,
            updated_at,last_seen_at FROM android_instances WHERE id=?''',
            (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/{instance_id}/runtime-heartbeat')
def instance_runtime_heartbeat(instance_id: str, request: Request):
    """Record a distinct check-in from a component running inside Android."""
    supplied = request.headers.get('authorization', '')
    if not supplied.startswith('Bearer '):
        raise HTTPException(401, 'Missing or invalid instance bearer token')
    token_hash = hashlib.sha256(supplied[7:].encode('utf-8')).hexdigest()
    checked_in_at = now()
    with connect() as db:
        instance = db.execute('SELECT heartbeat_token_hash FROM android_instances WHERE id=?',
                              (instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        stored_hash = instance['heartbeat_token_hash']
        if not stored_hash or not hmac.compare_digest(token_hash, stored_hash):
            raise HTTPException(401, 'Missing or invalid instance bearer token')
        db.execute('''UPDATE android_instances
                      SET runtime_seen_at=?,runtime_verified_at=?,updated_at=?
                      WHERE id=?''',
                   (checked_in_at, checked_in_at, checked_in_at, instance_id))
        updated = db.execute('''SELECT id,name,runtime_seen_at,runtime_verified_at
                                 FROM android_instances WHERE id=?''',
                             (instance_id,)).fetchone()
    return dict(updated)


@app.post('/api/instances/health/reconcile')
def reconcile_instance_health(stale_after_seconds: int = 300):
    """Mark heartbeat-managed online instances offline after a configurable silence."""
    try:
        return reconcile_stale_instances(stale_after_seconds)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/instances/health')
def instance_health(stale_after_seconds: int = 300):
    """Explain each instance's heartbeat state without exposing credential material."""
    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise HTTPException(422, 'stale_after_seconds must be between 30 and 86400')
    current = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute('''SELECT i.id,i.name,i.provider,i.region,i.status,
            i.last_seen_at,i.runtime_seen_at,p.provider_name,p.provider_state,
            p.external_id,p.simulated,
            CASE WHEN i.heartbeat_token_hash IS NULL OR i.heartbeat_token_hash='' THEN 0 ELSE 1 END
            AS heartbeat_configured
            FROM android_instances i
            LEFT JOIN provider_resources p ON p.instance_id=i.id
            ORDER BY i.created_at,i.name''').fetchall()
    instances = []
    for row in rows:
        item = dict(row)
        item['heartbeat_configured'] = bool(item['heartbeat_configured'])
        item['provider_health'] = 'unmanaged'
        if item.get('provider_name'):
            if item.get('simulated'):
                item['provider_health'] = 'simulated'
            elif item.get('provider_state') == 'running':
                item['provider_health'] = 'running'
            elif item.get('provider_state') in {'stopped', 'exited', 'dead'}:
                item['provider_health'] = 'stopped'
            else:
                item['provider_health'] = 'unknown'
        item['runtime_age_seconds'] = None
        item['runtime_health'] = 'unverified'
        if item.get('runtime_seen_at'):
            try:
                runtime_seen = datetime.fromisoformat(item['runtime_seen_at'].replace('Z', '+00:00'))
                if runtime_seen.tzinfo is None or runtime_seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                item['runtime_age_seconds'] = max(0, int((current - runtime_seen.astimezone(timezone.utc)).total_seconds()))
                item['runtime_health'] = 'verified' if item['runtime_age_seconds'] <= stale_after_seconds else 'overdue'
            except ValueError:
                item['runtime_health'] = 'invalid_timestamp'
        item['age_seconds'] = None
        if not item['heartbeat_configured']:
            item['health'] = 'not_configured'
            item['diagnosis'] = 'No heartbeat credential has been generated for this instance.'
        elif not item['last_seen_at']:
            item['health'] = 'waiting_first_checkin'
            item['diagnosis'] = 'Credential exists, but this instance has never checked in.'
        else:
            try:
                seen = datetime.fromisoformat(item['last_seen_at'].replace('Z', '+00:00'))
                if seen.tzinfo is None or seen.utcoffset() is None:
                    raise ValueError('timestamp has no timezone')
                age = max(0, int((current - seen.astimezone(timezone.utc)).total_seconds()))
            except ValueError:
                item['health'] = 'invalid_timestamp'
                item['diagnosis'] = 'Stored check-in timestamp is invalid; inspect the instance record.'
            else:
                item['age_seconds'] = age
                if age <= stale_after_seconds and item['status'] == 'online':
                    item['health'] = 'healthy'
                    item['diagnosis'] = 'Host heartbeat is recent. Android runtime remains unverified until its own component checks in.'
                elif age > stale_after_seconds:
                    item['health'] = 'overdue'
                    item['diagnosis'] = 'Host agent check-in is overdue; verify the agent, network, and endpoint.'
                else:
                    item['health'] = 'offline'
                    item['diagnosis'] = 'Last check-in is recent, but the instance is marked offline.'
        instances.append(item)
    counts = {}
    runtime_counts = {}
    for item in instances:
        counts[item['health']] = counts.get(item['health'], 0) + 1
        runtime_health = item['runtime_health']
        runtime_counts[runtime_health] = runtime_counts.get(runtime_health, 0) + 1
    return {
        'stale_after_seconds': stale_after_seconds,
        'total': len(instances),
        'counts': counts,
        'runtime_counts': runtime_counts,
        'runtime_verified': runtime_counts.get('verified', 0),
        'runtime_overdue': runtime_counts.get('overdue', 0),
        'instances': instances,
    }


@app.post('/api/assignments', status_code=status.HTTP_201_CREATED)
def assign_account(payload: AssignmentCreate):
    with connect() as db:
        account = db.execute('SELECT id,status FROM accounts WHERE id=?', (payload.account_id,)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        if account['status'] != 'active':
            raise HTTPException(409, 'Only active accounts can be assigned')
        instance = db.execute('SELECT id,status FROM android_instances WHERE id=?',
                                (payload.instance_id,)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['status'] != 'online':
            raise HTTPException(409, 'Only online Android instances can receive new assignments')
        try:
            assignment_id = str(uuid4())
            db.execute('INSERT INTO assignments(id,account_id,instance_id,assigned_at) VALUES(?,?,?,?)',
                       (assignment_id, payload.account_id, payload.instance_id, now()))
        except IntegrityError as exc:
            raise HTTPException(409, 'Account or instance already has an active assignment') from exc
    return {'id': assignment_id, 'account_id': payload.account_id, 'instance_id': payload.instance_id, 'status': 'assigned'}

@app.get('/api/assignments')
def list_assignments():
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
          a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
          FROM assignments a JOIN accounts ac ON ac.id=a.account_id
          JOIN android_instances i ON i.id=a.instance_id
          WHERE a.released_at IS NULL ORDER BY a.assigned_at''').fetchall()
    return [dict(row) for row in rows]


@app.post('/api/assignments/{assignment_id}/release')
def release_assignment(assignment_id: str):
    """Release an active account-to-instance assignment while retaining its history."""
    released_at = now()
    with connect() as db:
        cursor = db.execute('''UPDATE assignments SET released_at=?
            WHERE id=? AND released_at IS NULL''', (released_at, assignment_id))
        if cursor.rowcount == 0:
            exists = db.execute('SELECT id FROM assignments WHERE id=?', (assignment_id,)).fetchone()
            if not exists:
                raise HTTPException(404, 'Assignment not found')
            raise HTTPException(409, 'Assignment has already been released')
        row = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id WHERE a.id=?''',
            (assignment_id,)).fetchone()
    return dict(row)


@app.get('/api/assignments/history')
def assignment_history(limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id
            ORDER BY a.assigned_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]

@app.post('/api/activity', status_code=status.HTTP_201_CREATED)
def create_activity(payload: ActivityCreate):
    with connect() as db:
        if not db.execute('SELECT id FROM accounts WHERE id=?', (payload.account_id,)).fetchone():
            raise HTTPException(404, 'Account not found')
        occurred_at = now()
        if payload.occurred_at:
            try:
                parsed_time = datetime.fromisoformat(payload.occurred_at.replace('Z', '+00:00'))
            except ValueError as exc:
                raise HTTPException(422, 'occurred_at must be a valid ISO 8601 timestamp') from exc
            if parsed_time.tzinfo is None or parsed_time.utcoffset() is None:
                raise HTTPException(422, 'occurred_at must include a timezone, such as Z or +00:00')
            occurred_at = parsed_time.isoformat()
        record = {
            'id': str(uuid4()),
            'account_id': payload.account_id,
            'activity_type': payload.activity_type,
            'amount': payload.amount,
            'details': payload.details.strip() if payload.details else None,
            'occurred_at': occurred_at,
            'created_at': now(),
        }
        db.execute('''INSERT INTO account_activity
            (id,account_id,activity_type,amount,details,occurred_at,created_at)
            VALUES(:id,:account_id,:activity_type,:amount,:details,:occurred_at,:created_at)''', record)
    return record

@app.get('/api/activity')
def list_activity(account_id: str | None = None, limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        if account_id:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id WHERE x.account_id=?
                ORDER BY x.occurred_at DESC LIMIT ?''', (account_id, limit)).fetchall()
        else:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id
                ORDER BY x.occurred_at DESC LIMIT ?''', (limit,)).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/activity/summary')
def activity_summary(account_id: str | None = None, activity_type: str | None = None):
    """Return aggregate activity totals, optionally filtered by account and type."""
    allowed_types = {'stamina', 'rally', 'event_points', 'upgrade', 'note'}
    if activity_type is not None and activity_type not in allowed_types:
        raise HTTPException(422, 'Unsupported activity_type')
    filters = []
    params = []
    if account_id:
        filters.append('x.account_id=?')
        params.append(account_id)
    if activity_type:
        filters.append('x.activity_type=?')
        params.append(activity_type)
    where = ('WHERE ' + ' AND '.join(filters)) if filters else ''
    with connect() as db:
        rows = db.execute(f'''SELECT x.account_id, a.label AS account_label, x.activity_type,
            COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount,
            MAX(x.occurred_at) AS last_occurred_at
            FROM account_activity x JOIN accounts a ON a.id=x.account_id {where}
            GROUP BY x.account_id, a.label, x.activity_type
            ORDER BY a.label, x.activity_type''', params).fetchall()
        totals = db.execute(f'''SELECT COUNT(*) AS entries,
            COALESCE(SUM(x.amount), 0) AS total_amount
            FROM account_activity x {where}''', params).fetchone()
    return {
        'entries': totals['entries'],
        'total_amount': totals['total_amount'],
        'by_account_and_type': [dict(row) for row in rows],
    }


class ShowdownQuestOfferItem(BaseModel):
    offer_id: str = Field(min_length=1, max_length=120)
    quest_name: str = Field(min_length=1, max_length=160)
    points: int = Field(gt=0, le=1000000)
    available: bool = True


class ShowdownQuestOfferBatch(BaseModel):
    # OCR output is never trusted directly; the operator must explicitly confirm the board.
    confirmed_by_operator: bool
    offers: list[ShowdownQuestOfferItem] = Field(max_length=500)


class ShowdownRecommendationBatch(BaseModel):
    nest_ids: list[str] = Field(min_length=1, max_length=5760)


@app.put('/api/showdown/events/{event_id}/quest-offers')
def observe_showdown_quest_offers(event_id: str, payload: ShowdownQuestOfferBatch):
    """Store an operator-confirmed quest-board snapshot; never claims, clears, or accepts offers."""
    if payload.confirmed_by_operator is not True:
        raise HTTPException(422, 'Quest offers require explicit operator confirmation')
    offer_ids = [item.offer_id.strip() for item in payload.offers]
    if any(not offer_id for offer_id in offer_ids) or len(set(offer_ids)) != len(offer_ids):
        raise HTTPException(422, 'Offer IDs must be non-empty and unique')
    observed_at = now()
    with connect() as db:
        if not db.execute('SELECT id FROM showdown_events WHERE id=?', (event_id,)).fetchone():
            raise HTTPException(404, 'Showdown event not found')
        # Each request is a complete board snapshot; omitted offers expire.
        db.execute('UPDATE showdown_quest_offers SET available=0 WHERE event_id=?', (event_id,))
        for item in payload.offers:
            db.execute(
                """INSERT INTO showdown_quest_offers
                   (event_id,offer_id,quest_name,points,available,observed_at)
                   VALUES(?,?,?,?,?,?)
                   ON CONFLICT(event_id,offer_id) DO UPDATE SET
                     quest_name=excluded.quest_name,points=excluded.points,
                     available=excluded.available,observed_at=excluded.observed_at""",
                (event_id,item.offer_id.strip(),item.quest_name.strip(),
                 item.points,int(item.available),observed_at)
            )
    return {
        'event_id': event_id, 'observed_offers': len(payload.offers),
        'available_offers': sum(1 for item in payload.offers if item.available),
        'observed_at': observed_at,
        'board_control': 'R4-managed; operator-confirmed offers only; never claimed, cleared, or accepted',
        'confirmed_by_operator': True,
    }


@app.get('/api/showdown/events/{event_id}/nests/{nest_id}/recommendation')
def recommend_showdown_quest(event_id: str, nest_id: str):
    """Recommend the smallest available offer meeting this nest's remaining target."""
    with connect() as db:
        event = db.execute('SELECT * FROM showdown_events WHERE id=?', (event_id,)).fetchone()
        if not event:
            raise HTTPException(404, 'Showdown event not found')
        progress = db.execute(
            'SELECT points FROM showdown_nest_progress WHERE event_id=? AND nest_id=?',
            (event_id,nest_id)
        ).fetchone()
        current_points = progress['points'] if progress else 0
        remaining = max(0,event['target_points']-current_points)
        if remaining == 0:
            return {
                'event_id':event_id,'nest_id':nest_id,'current_points':current_points,
                'points_remaining':0,'target_met':True,'recommendation':None,
                'reason':'Nest has already reached the 2,400-point target.',
            }
        offer = db.execute(
            """SELECT offer_id,quest_name,points,observed_at
               FROM showdown_quest_offers
               WHERE event_id=? AND available=1 AND points>=? AND observed_at>=?
               ORDER BY points ASC,observed_at DESC LIMIT 1""",
            (event_id,remaining,(datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat())
        ).fetchone()
        if not offer:
            return {
                'event_id':event_id,'nest_id':nest_id,'current_points':current_points,
                'points_remaining':remaining,'target_met':False,'recommendation':None,
                'reason':'No fresh (last five minutes), currently observed available offer meets the remaining points. Capture the board again before retrying.',
            }
    return {
        'event_id':event_id,'nest_id':nest_id,'current_points':current_points,
        'points_remaining':remaining,'target_met':False,
        'recommendation':dict(offer),
        'action_required':'Operator/R4 confirmation; this endpoint does not accept the quest.',
    }


@app.post('/api/showdown/events/{event_id}/recommendations')
def recommend_showdown_quests_batch(
    event_id: str, payload: ShowdownRecommendationBatch
):
    """Return recommendations for up to 5,760 nests; never accepts quests or collects rewards."""
    nest_ids = [nest_id.strip() for nest_id in payload.nest_ids]
    if any(not nest_id for nest_id in nest_ids) or len(set(nest_ids)) != len(nest_ids):
        raise HTTPException(422, 'Batch nest IDs must be non-empty and unique')
    cutoff = (datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat()
    with connect() as db:
        event = db.execute('SELECT * FROM showdown_events WHERE id=?', (event_id,)).fetchone()
        if not event:
            raise HTTPException(404, 'Showdown event not found')
        results = []
        for nest_id in nest_ids:
            progress = db.execute(
                'SELECT points FROM showdown_nest_progress WHERE event_id=? AND nest_id=?',
                (event_id, nest_id),
            ).fetchone()
            current_points = progress['points'] if progress else 0
            remaining = max(0, event['target_points'] - current_points)
            offer = None
            if remaining:
                row = db.execute(
                    """SELECT offer_id,quest_name,points,observed_at
                       FROM showdown_quest_offers
                       WHERE event_id=? AND available=1 AND points>=? AND observed_at>=?
                       ORDER BY points ASC,observed_at DESC LIMIT 1""",
                    (event_id, remaining, cutoff),
                ).fetchone()
                offer = dict(row) if row else None
            results.append({
                'nest_id': nest_id,
                'current_points': current_points,
                'points_remaining': remaining,
                'target_met': remaining == 0,
                'recommendation': offer,
                'reason': (
                    'Nest has already reached the event target.'
                    if remaining == 0 else
                    'Operator/R4 review required; this endpoint does not accept the quest.'
                    if offer else
                    'No fresh, operator-confirmed available offer meets the remaining points.'
                ),
            })
    return {
        'event_id': event_id,
        'target_points_per_nest': event['target_points'],
        'requested_nests': len(results),
        'recommendations': results,
        'board_control': 'R4-managed; recommendations only; no quest acceptance or reward collection',
    }

# Keep the dashboard mount last so it cannot shadow API routes.
app.mount('/', StaticFiles(directory=Path(__file__).parent / 'static', html=True), name='dashboard')

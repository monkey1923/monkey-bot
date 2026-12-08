"""Monkey Bot API for account registry and activity logging."""
from datetime import datetime, timezone, timedelta
import hashlib
import json
import secrets
from pathlib import Path
from typing import Literal
from uuid import uuid4
from fastapi import FastAPI, HTTPException, Request, status, Header
from fastapi.responses import JSONResponse
import hmac
import os
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlite3 import IntegrityError
from .database import connect, initialize_database, database_path
from .instance_scheduler import HostCapacity, InstanceScheduler
from .maintenance import reconcile_stale_instances
from .screen_relay import ScreenRelay
from .inventory_task_queue import NestTaskQueue

app = FastAPI(title='Monkey Bot API', version='0.4.0')

async def _host_token_can_access(request: Request, host_id: str) -> bool:
    path = request.url.path
    if request.method == 'POST' and path == f'/api/runtime/hosts/{host_id}/register':
        return True
    if request.method == 'POST' and path == f'/api/runtime/hosts/{host_id}/heartbeat':
        return True
    if request.method == 'POST' and path == f'/api/runtime/hosts/{host_id}/claim':
        return True
    if request.method == 'GET' and path == f'/api/runtime/hosts/{host_id}/leases':
        return True
    if request.method == 'POST' and path in {
        f'/api/runtime/hosts/{host_id}/ownership/acquire',
        f'/api/runtime/hosts/{host_id}/ownership/release',
    }:
        return True
    if request.method == 'GET' and path == f'/api/runtime/hosts/{host_id}/screen-requests/next':
        return True
    if request.method == 'POST' and path.startswith(f'/api/runtime/hosts/{host_id}/screen-requests/') and path.endswith(('/complete', '/fail')):
        return True
    if request.method == 'POST' and path == '/api/runtime/schedule':
        return request.query_params.get('host_id') == host_id
    if request.method == 'POST' and path.startswith('/api/runtime/instances/'):
        return path.endswith(('/started', '/heartbeat', '/release'))
    return False


@app.middleware('http')
async def require_api_token(request: Request, call_next):
    public_paths = {'/health', '/api/auth/register', '/api/auth/login', '/api/runtime/hosts/enroll'}
    if request.url.path in public_paths:
        return await call_next(request)
    instance_heartbeat = (request.method == 'POST' and
        request.url.path.startswith('/api/instances/') and
        (request.url.path.endswith('/heartbeat') or
         request.url.path.endswith('/runtime-heartbeat')))
    protected = (request.url.path.startswith('/api/') and not instance_heartbeat) or request.url.path in {
        '/docs', '/redoc', '/openapi.json'
    }
    if protected:
        configured_token = os.getenv('MONKEY_BOT_API_TOKEN', '')
        supplied = request.headers.get('authorization', '')
        expected = f'Bearer {configured_token}' if configured_token else ''
        if configured_token and hmac.compare_digest(supplied, expected):
            request.state.auth_kind = 'admin'
        else:
            bearer = supplied[7:] if supplied.startswith('Bearer ') else ''
            bearer_hash = hashlib.sha256(bearer.encode('utf-8')).hexdigest() if bearer else ''
            with connect() as db:
                host_credential = db.execute(
                    'SELECT host_id FROM runtime_host_credentials WHERE token_hash=? AND revoked_at IS NULL',
                    (bearer_hash,)
                ).fetchone() if bearer_hash else None
                user_credential = db.execute(
                    'SELECT id,user_id FROM user_api_tokens WHERE token_hash=? AND revoked_at IS NULL',
                    (bearer_hash,)
                ).fetchone() if bearer_hash else None
            if host_credential and await _host_token_can_access(request, host_credential['host_id']):
                host_id = host_credential['host_id']
                # Guest-control operations are fenced by the current live agent
                # ownership lease. A valid host API credential alone is not enough:
                # a stale agent must not control guests after ownership takeover.
                path = request.url.path
                ownership_exempt = (
                    path == f'/api/runtime/hosts/{host_id}/register' or
                    path == f'/api/runtime/hosts/{host_id}/heartbeat' or
                    path in {
                        f'/api/runtime/hosts/{host_id}/ownership/acquire',
                        f'/api/runtime/hosts/{host_id}/ownership/release',
                    }
                )
                if not ownership_exempt:
                    supplied_owner = request.headers.get('X-Monkey-Agent-Ownership', '')
                    if not get_scheduler().validate_host_agent_ownership(host_id, supplied_owner):
                        return JSONResponse(status_code=409, content={
                            'detail': 'Host agent ownership is missing, expired, or held by another agent.'
                        })
                request.state.runtime_host_id = host_id
                request.state.auth_kind = 'runtime_host'
            elif user_credential:
                allowed_user_paths = {
                    '/api/users/me', '/api/users/workspaces', '/api/auth/logout',
                    '/api/auth/accept-invite', '/api/accounts', '/api/instances',
                    '/api/assignments', '/api/activity', '/api/activity/summary',
                    '/api/users/me/tokens', '/api/runtime/instances/queue',
                }
                allowed_user_prefixes = (
                    '/api/accounts/', '/api/instances/', '/api/assignments/',
                    '/api/workspaces/', '/api/users/me/tokens/',
                )
                is_workspace_data_route = (
                    request.url.path in allowed_user_paths or
                    any(request.url.path.startswith(prefix) for prefix in allowed_user_prefixes)
                )
                is_workspace_invite_route = request.url.path.startswith('/api/workspaces/') and request.url.path.endswith('/invites')
                if is_workspace_invite_route:
                    allowed_user_paths.add(request.url.path)
                if not is_workspace_data_route and request.url.path not in allowed_user_paths:
                    return JSONResponse(status_code=403, content={
                        'detail': 'Player access to fleet data is not enabled until workspace isolation is complete.'
                    })
                request.state.user_id = user_credential['user_id']
                request.state.user_token_id = user_credential['id']
                request.state.auth_kind = 'player'
                with connect() as db:
                    db.execute(
                        'UPDATE user_api_tokens SET last_used_at=? WHERE id=?',
                        (now(), user_credential['id'])
                    )
            else:
                detail = 'Missing or invalid bearer token'
                if not configured_token:
                    detail = 'API administrator authentication is not configured.'
                return JSONResponse(status_code=401, content={'detail': detail})
    return await call_next(request)

scheduler: InstanceScheduler | None = None
screen_relay: ScreenRelay | None = None
nest_task_queue: NestTaskQueue | None = None

@app.on_event('startup')
def startup():
    global scheduler, screen_relay, nest_task_queue
    initialize_database()
    scheduler_path = Path(os.getenv(
        'MONKEY_BOT_SCHEDULER_DB',
        str(database_path().with_name('instance-scheduler.sqlite3'))
    )).expanduser()
    scheduler_path.parent.mkdir(parents=True, exist_ok=True)
    # The active limit is a safety ceiling, not a target. Actual concurrency
    # is further bounded by each connected host's measured CPU/RAM/disk limits.
    active_limit = int(os.getenv('MONKEY_BOT_ACTIVE_LIMIT', '500'))
    profile_capacity_raw = os.getenv('MONKEY_BOT_PROFILE_CAPACITY', '').strip()
    profile_capacity = int(profile_capacity_raw) if profile_capacity_raw else None
    scheduler = InstanceScheduler(
        scheduler_path,
        active_limit=active_limit,
        total_capacity_limit=profile_capacity,
    )
    relay_path = Path(os.getenv('MONKEY_BOT_SCREEN_RELAY_DB', str(database_path().with_name('screen-relay.sqlite3')))).expanduser()
    screen_relay = ScreenRelay(relay_path)
    queue_path = Path(os.getenv('MONKEY_BOT_NEST_TASK_QUEUE_DB', str(database_path().with_name('nest-task-queue.sqlite3')))).expanduser()
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    nest_task_queue = NestTaskQueue(queue_path)

def get_scheduler() -> InstanceScheduler:
    if scheduler is None:
        raise HTTPException(503, 'Runtime scheduler has not initialized')
    return scheduler

def request_workspace_id(request: Request, db) -> str:
    """Resolve the active workspace and enforce membership for player tokens."""
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        return 'default'
    workspace_id = request.headers.get('X-Monkey-Workspace', '').strip()
    if not workspace_id:
        raise HTTPException(400, 'Select a workspace using the X-Monkey-Workspace header.')
    membership = db.execute(
        'SELECT workspace_id FROM workspace_memberships WHERE workspace_id=? AND user_id=?',
        (workspace_id, user_id)
    ).fetchone()
    if not membership:
        raise HTTPException(403, 'You are not a member of this workspace.')
    return workspace_id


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

class ActivityCreate(BaseModel):
    account_id: str
    activity_type: Literal['stamina', 'rally', 'event_points', 'upgrade', 'note']
    amount: float | None = Field(default=None, ge=0, le=1_000_000_000_000)
    details: str | None = Field(default=None, max_length=1000)
    occurred_at: str | None = Field(default=None, max_length=40)

class PlayerRegister(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=12, max_length=256)
    workspace_name: str = Field(min_length=1, max_length=80)


class WorkspaceInviteAccept(BaseModel):
    invite_token: str = Field(min_length=20, max_length=256)


class WorkspaceMemberRoleUpdate(BaseModel):
    role: Literal['admin', 'member']


class WorkspaceInviteCreate(BaseModel):
    role: Literal['admin', 'member'] = 'member'
    expires_in_days: int = Field(default=7, ge=1, le=30)


class PlayerLogin(BaseModel):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=1, max_length=256)


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    iterations = 310_000
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, iterations)
    return f"pbkdf2_sha256\u0024{iterations}\u0024{salt.hex()}\u0024{digest.hex()}"


def _password_matches(password: str, encoded: str) -> bool:
    try:
        algorithm, iterations, salt_hex, expected_hex = encoded.split('\u0024', 3)
        if algorithm != 'pbkdf2_sha256':
            return False
        actual = hashlib.pbkdf2_hmac(
            'sha256', password.encode('utf-8'), bytes.fromhex(salt_hex), int(iterations)
        ).hex()
        return hmac.compare_digest(actual, expected_hex)
    except (ValueError, TypeError):
        return False


def _new_player_token(db, user_id: str, label: str = 'web login') -> str:
    token = 'mbu_' + secrets.token_urlsafe(36)
    db.execute(
        'INSERT INTO user_api_tokens(id,user_id,token_hash,label,created_at) VALUES(?,?,?,?,?)',
        (str(uuid4()), user_id, hashlib.sha256(token.encode('utf-8')).hexdigest(), label, now())
    )
    return token


@app.post('/api/auth/register', status_code=status.HTTP_201_CREATED)
def register_player(payload: PlayerRegister):
    if os.getenv('MONKEY_BOT_ALLOW_SIGNUP', 'false').lower() not in {'1', 'true', 'yes'}:
        raise HTTPException(403, 'New player registration is currently invite-only.')
    email = payload.email.strip().lower()
    workspace_name = payload.workspace_name.strip()
    if not email or '@' not in email or not workspace_name:
        raise HTTPException(422, 'A valid email and non-blank workspace name are required.')
    user_id, workspace_id = str(uuid4()), str(uuid4())
    with connect() as db:
        try:
            db.execute(
                'INSERT INTO users(id,email,password_hash,created_at,updated_at) VALUES(?,?,?,?,?)',
                (user_id, email, _password_hash(payload.password), now(), now())
            )
        except IntegrityError as exc:
            raise HTTPException(409, 'An account with that email already exists.') from exc
        db.execute(
            'INSERT INTO workspaces(id,name,created_at) VALUES(?,?,?)',
            (workspace_id, workspace_name, now())
        )
        db.execute(
            'INSERT INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)',
            (workspace_id, user_id, 'owner', now())
        )
        token = _new_player_token(db, user_id)
    return {
        'user': {'id': user_id, 'email': email},
        'workspace': {'id': workspace_id, 'name': workspace_name, 'role': 'owner'},
        'access_token': token, 'token_type': 'bearer',
    }


@app.post('/api/auth/login')
def login_player(payload: PlayerLogin):
    email = payload.email.strip().lower()
    with connect() as db:
        user = db.execute(
            "SELECT id,email,password_hash,status FROM users WHERE email=? COLLATE NOCASE",
            (email,)
        ).fetchone()
        if not user or user['status'] != 'active' or not _password_matches(payload.password, user['password_hash']):
            raise HTTPException(401, 'Invalid email or password.')
        token = _new_player_token(db, user['id'])
    return {
        'user': {'id': user['id'], 'email': user['email']},
        'access_token': token, 'token_type': 'bearer',
    }


def _require_workspace_role(db, workspace_id: str, user_id: str, allowed: tuple[str, ...]):
    membership = db.execute(
        'SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?',
        (workspace_id, user_id)
    ).fetchone()
    if not membership or membership['role'] not in allowed:
        raise HTTPException(403, 'You do not have permission to manage this workspace.')
    return membership['role']


@app.get('/api/workspaces/{workspace_id}/capacity')
def workspace_capacity(workspace_id: str, request: Request):
    """Return workspace usage and configured fleet ceilings; this is not a reservation."""
    with connect() as db:
        selected_workspace = request_workspace_id(request, db)
        if selected_workspace != workspace_id:
            raise HTTPException(403, 'You are not a member of this workspace.')
        accounts = db.execute(
            'SELECT COUNT(*) AS total FROM accounts WHERE workspace_id=?',
            (workspace_id,)
        ).fetchone()['total']
        profiles = db.execute(
            'SELECT COUNT(*) AS total FROM android_instances WHERE workspace_id=?',
            (workspace_id,)
        ).fetchone()['total']
        assigned = db.execute(
            'SELECT COUNT(*) AS total FROM assignments WHERE workspace_id=? AND released_at IS NULL',
            (workspace_id,)
        ).fetchone()['total']
        fleet_profiles = db.execute(
            'SELECT COUNT(*) AS total FROM android_instances'
        ).fetchone()['total']
    profile_limit_raw = os.getenv('MONKEY_BOT_PROFILE_CAPACITY', '').strip()
    profile_limit = max(0, int(profile_limit_raw)) if profile_limit_raw else None
    active_limit = max(0, int(os.getenv('MONKEY_BOT_ACTIVE_LIMIT', '500')))
    return {
        'workspace_id': workspace_id,
        'accounts': accounts,
        'profiles': profiles,
        'assigned_profiles': assigned,
        'unassigned_profiles': profiles - assigned,
        'fleet_profiles_registered': fleet_profiles,
        'configured_profile_limit': profile_limit,
        'configured_active_limit': active_limit,
        'profile_slots_remaining_global': (max(0, profile_limit - fleet_profiles) if profile_limit is not None else None),
        'runtime_scheduler': get_scheduler().workspace_usage(workspace_id),
        'note': 'Workspace runtime limits are enforced when profiles are queued and dispatched. Actual running capacity also depends on healthy host resources.'
    }


@app.post('/api/workspaces/{workspace_id}/invites', status_code=status.HTTP_201_CREATED)
def create_workspace_invite(workspace_id: str, payload: WorkspaceInviteCreate, request: Request):
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    raw_token = 'mbi_' + secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(raw_token.encode('utf-8')).hexdigest()
    created_at = datetime.now(timezone.utc)
    expires_at = (created_at + __import__('datetime').timedelta(days=payload.expires_in_days)).isoformat()
    invite_id = str(uuid4())
    with connect() as db:
        role = _require_workspace_role(db, workspace_id, user_id, ('owner', 'admin'))
        if role == 'admin' and payload.role != 'member':
            raise HTTPException(403, 'Workspace admins may invite members but cannot grant admin access.')
        db.execute(
            '''INSERT INTO workspace_invites(
                id,workspace_id,token_hash,role,created_by_user_id,expires_at,created_at
            ) VALUES(?,?,?,?,?,?,?)''',
            (invite_id, workspace_id, token_hash, payload.role, user_id, expires_at, now())
        )
    return {
        'id': invite_id, 'workspace_id': workspace_id, 'role': payload.role,
        'expires_at': expires_at, 'invite_token': raw_token,
    }


@app.get('/api/workspaces/{workspace_id}/members')
def list_workspace_members(workspace_id: str, request: Request):
    """List workspace member identities and roles for owners/admins only."""
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        _require_workspace_role(db, workspace_id, user_id, ('owner', 'admin'))
        rows = db.execute(
            '''SELECT u.id AS user_id,u.email,m.role,m.created_at AS joined_at
               FROM workspace_memberships m
               JOIN users u ON u.id=m.user_id
               WHERE m.workspace_id=? AND u.status='active'
               ORDER BY CASE m.role WHEN 'owner' THEN 0 WHEN 'admin' THEN 1 ELSE 2 END,
                        u.email COLLATE NOCASE''',
            (workspace_id,)
        ).fetchall()
    return {'workspace_id': workspace_id, 'members': [dict(row) for row in rows]}


@app.put('/api/workspaces/{workspace_id}/members/{member_user_id}/role')
def update_workspace_member_role(
    workspace_id: str, member_user_id: str,
    payload: WorkspaceMemberRoleUpdate, request: Request,
):
    """Only the workspace owner may promote or demote admins and members."""
    actor_id = getattr(request.state, 'user_id', None)
    if not actor_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        _require_workspace_role(db, workspace_id, actor_id, ('owner',))
        target = db.execute(
            'SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?',
            (workspace_id, member_user_id),
        ).fetchone()
        if not target:
            raise HTTPException(404, 'Workspace member not found.')
        if target['role'] == 'owner':
            raise HTTPException(409, 'Workspace ownership cannot be changed here.')
        changed = db.execute(
            '''UPDATE workspace_memberships SET role=?
               WHERE workspace_id=? AND user_id=? AND role IN ('admin','member')''',
            (payload.role, workspace_id, member_user_id),
        )
        if changed.rowcount != 1:
            raise HTTPException(409, 'Workspace membership changed; refresh and try again.')
    return {'workspace_id': workspace_id, 'user_id': member_user_id,
            'role': payload.role, 'updated': True}


@app.delete('/api/workspaces/{workspace_id}/members/{member_user_id}')
def remove_workspace_member(workspace_id: str, member_user_id: str, request: Request):
    """Remove a member without allowing admins to remove owners or fellow admins."""
    actor_id = getattr(request.state, 'user_id', None)
    if not actor_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        actor_role = _require_workspace_role(
            db, workspace_id, actor_id, ('owner', 'admin')
        )
        target = db.execute(
            'SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?',
            (workspace_id, member_user_id),
        ).fetchone()
        if not target:
            raise HTTPException(404, 'Workspace member not found.')
        if target['role'] == 'owner':
            raise HTTPException(409, 'Workspace owners cannot be removed.')
        if actor_role == 'admin' and target['role'] != 'member':
            raise HTTPException(403, 'Admins can remove members only.')
        if actor_id == member_user_id:
            raise HTTPException(409, 'Use workspace ownership transfer before leaving as its owner.')
        deleted = db.execute(
            'DELETE FROM workspace_memberships WHERE workspace_id=? AND user_id=?',
            (workspace_id, member_user_id),
        )
        if deleted.rowcount != 1:
            raise HTTPException(409, 'Workspace membership changed; refresh and try again.')
    return {'workspace_id': workspace_id, 'user_id': member_user_id, 'removed': True}


@app.get('/api/workspaces/{workspace_id}/invites')
def list_workspace_invites(workspace_id: str, request: Request):
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        _require_workspace_role(db, workspace_id, user_id, ('owner', 'admin'))
        rows = db.execute(
            '''SELECT id,workspace_id,role,created_by_user_id,expires_at,accepted_at,created_at
               FROM workspace_invites WHERE workspace_id=? ORDER BY created_at DESC''',
            (workspace_id,)
        ).fetchall()
    return [dict(row) for row in rows]


@app.delete('/api/workspaces/{workspace_id}/invites/{invite_id}')
def revoke_workspace_invite(workspace_id: str, invite_id: str, request: Request):
    """Revoke a pending invite; only workspace owners and admins may do so."""
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        _require_workspace_role(db, workspace_id, user_id, ('owner', 'admin'))
        invite = db.execute(
            'SELECT id,accepted_at FROM workspace_invites WHERE id=? AND workspace_id=?',
            (invite_id, workspace_id)
        ).fetchone()
        if not invite:
            raise HTTPException(404, 'Invitation not found.')
        if invite['accepted_at']:
            raise HTTPException(409, 'An accepted invitation cannot be revoked.')
        deleted = db.execute(
            'DELETE FROM workspace_invites WHERE id=? AND workspace_id=? AND accepted_at IS NULL',
            (invite_id, workspace_id)
        )
        if deleted.rowcount != 1:
            raise HTTPException(409, 'Invitation is no longer pending.')
    return {'invite_id': invite_id, 'revoked': True}


@app.post('/api/auth/accept-invite')
def accept_workspace_invite(payload: WorkspaceInviteAccept, request: Request):
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    token_hash = hashlib.sha256(payload.invite_token.encode('utf-8')).hexdigest()
    current = datetime.now(timezone.utc)
    with connect() as db:
        invite = db.execute(
            'SELECT * FROM workspace_invites WHERE token_hash=?',
            (token_hash,)
        ).fetchone()
        if not invite:
            raise HTTPException(404, 'Invitation not found.')
        if invite['accepted_at']:
            raise HTTPException(409, 'Invitation has already been accepted.')
        try:
            expires = datetime.fromisoformat(invite['expires_at'])
            if expires.tzinfo is None or expires.utcoffset() is None:
                raise ValueError('Invitation expiry has no timezone.')
        except ValueError as exc:
            raise HTTPException(409, 'Invitation expiry is invalid.') from exc
        if expires <= current:
            raise HTTPException(410, 'Invitation has expired.')
        # Claim the invitation before creating membership. The conditional update
        # makes acceptance single-use even when two requests race.
        claimed = db.execute(
            'UPDATE workspace_invites SET accepted_at=? WHERE id=? AND accepted_at IS NULL',
            (now(), invite['id'])
        )
        if claimed.rowcount != 1:
            raise HTTPException(409, 'Invitation has already been accepted.')
        db.execute(
            'INSERT OR IGNORE INTO workspace_memberships(workspace_id,user_id,role,created_at) VALUES(?,?,?,?)',
            (invite['workspace_id'], user_id, invite['role'], now())
        )
        membership = db.execute(
            'SELECT role FROM workspace_memberships WHERE workspace_id=? AND user_id=?',
            (invite['workspace_id'], user_id)
        ).fetchone()
    return {'workspace_id': invite['workspace_id'], 'role': membership['role'], 'status': 'accepted'}


@app.get('/api/users/me/tokens')
def list_player_tokens(request: Request):
    """List the current player's active and revoked API sessions without exposing secrets."""
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        rows = db.execute(
            '''SELECT id,label,created_at,last_used_at,revoked_at
               FROM user_api_tokens WHERE user_id=? ORDER BY created_at DESC''',
            (user_id,)
        ).fetchall()
    return [dict(row) for row in rows]


@app.delete('/api/users/me/tokens/{token_id}')
def revoke_player_token(token_id: str, request: Request):
    """Revoke only a token owned by the authenticated player; never expose raw tokens."""
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        cursor = db.execute(
            '''UPDATE user_api_tokens SET revoked_at=?
               WHERE id=? AND user_id=? AND revoked_at IS NULL''',
            (now(), token_id, user_id)
        )
        if cursor.rowcount != 1:
            exists = db.execute(
                'SELECT id FROM user_api_tokens WHERE id=? AND user_id=?',
                (token_id, user_id)
            ).fetchone()
            if not exists:
                raise HTTPException(404, 'Player session not found.')
            raise HTTPException(409, 'Player session has already been revoked.')
    return {'token_id': token_id, 'revoked': True}


@app.get('/api/users/me')
def player_me(request: Request):
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        user = db.execute(
            "SELECT id,email,created_at FROM users WHERE id=? AND status='active'",
            (user_id,)
        ).fetchone()
        if not user:
            raise HTTPException(401, 'Player account is unavailable.')
        memberships = db.execute(
            '''SELECT w.id,w.name,m.role FROM workspace_memberships m
               JOIN workspaces w ON w.id=m.workspace_id
               WHERE m.user_id=? ORDER BY w.created_at''',
            (user_id,)
        ).fetchall()
    return {'user': dict(user), 'workspaces': [dict(row) for row in memberships]}


@app.get('/api/users/workspaces')
def player_workspaces(request: Request):
    return player_me(request)['workspaces']


@app.post('/api/auth/logout')
def logout_player(request: Request):
    token_id = getattr(request.state, 'user_token_id', None)
    if not token_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    with connect() as db:
        db.execute(
            'UPDATE user_api_tokens SET revoked_at=? WHERE id=? AND revoked_at IS NULL',
            (now(), token_id)
        )
    return {'status': 'logged_out'}


@app.get('/health')
def health():
    return {'status': 'ok', 'service': 'monkey-bot-api', 'version': '0.4.0'}

@app.post('/api/accounts', status_code=status.HTTP_201_CREATED)
def create_account(payload: AccountCreate, request: Request):
    record = {'id': str(uuid4()), 'label': payload.label.strip(), 'game_server': payload.game_server,
              'account_reference': payload.account_reference, 'status': 'active', 'notes': payload.notes,
              'created_at': now(), 'updated_at': now()}
    if not record['label']:
        raise HTTPException(422, 'label must not be blank')
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        record['workspace_id'] = workspace_id
        db.execute('''INSERT INTO accounts(id,label,game_server,account_reference,status,notes,created_at,updated_at,workspace_id)
                      VALUES(:id,:label,:game_server,:account_reference,:status,:notes,:created_at,:updated_at,:workspace_id)''', record)
    return record

@app.get('/api/accounts')
def list_accounts(request: Request):
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        return [dict(row) for row in db.execute('SELECT * FROM accounts WHERE workspace_id=? ORDER BY created_at,label', (workspace_id,))]


class AccountStatusUpdate(BaseModel):
    status: Literal['active', 'paused', 'archived']


@app.patch('/api/accounts/{account_id}/status')
def update_account_status(account_id: str, payload: AccountStatusUpdate, request: Request):
    """Change account lifecycle status without deleting its activity history."""
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        account = db.execute('SELECT id,status FROM accounts WHERE id=? AND workspace_id=?', (account_id, workspace_id)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        db.execute('UPDATE accounts SET status=?,updated_at=? WHERE id=? AND workspace_id=?',
                   (payload.status, now(), account_id, workspace_id))
        updated = db.execute('SELECT * FROM accounts WHERE id=? AND workspace_id=?', (account_id, workspace_id)).fetchone()
    return dict(updated)

@app.post('/api/instances', status_code=status.HTTP_201_CREATED)
def create_instance(payload: InstanceCreate, request: Request):
    record = {'id': str(uuid4()), 'name': payload.name.strip(), 'provider': payload.provider,
              'region': payload.region, 'status': 'planned', 'endpoint': None,
              'created_at': now(), 'updated_at': now()}
    if not record['name']:
        raise HTTPException(422, 'name must not be blank')
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        record['workspace_id'] = workspace_id
        db.execute('''INSERT INTO android_instances(id,name,provider,region,status,endpoint,created_at,updated_at,workspace_id)
                      VALUES(:id,:name,:provider,:region,:status,:endpoint,:created_at,:updated_at,:workspace_id)''', record)
    return record

@app.get('/api/instances')
def list_instances(request: Request):
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        rows = db.execute('''SELECT id,name,provider,region,status,endpoint,created_at,
            updated_at,last_seen_at FROM android_instances WHERE workspace_id=? ORDER BY created_at,name''', (workspace_id,))
        return [dict(row) for row in rows]

class InstanceStatusUpdate(BaseModel):
    status: Literal['planned', 'provisioning', 'online', 'offline', 'error']


@app.patch('/api/instances/{instance_id}/status')
def update_instance_status(instance_id: str, payload: InstanceStatusUpdate, request: Request):
    """Update the recorded lifecycle state of an Android instance."""
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        instance = db.execute('SELECT id FROM android_instances WHERE id=? AND workspace_id=?', (instance_id, workspace_id)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        db.execute('UPDATE android_instances SET status=?,updated_at=? WHERE id=? AND workspace_id=?',
                   (payload.status, now(), instance_id, workspace_id))
        updated = db.execute('SELECT * FROM android_instances WHERE id=? AND workspace_id=?', (instance_id, workspace_id)).fetchone()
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
        db.execute('UPDATE android_instances SET runtime_seen_at=?,updated_at=? WHERE id=?',
                   (checked_in_at, checked_in_at, instance_id))
        updated = db.execute('SELECT id,name,runtime_seen_at FROM android_instances WHERE id=?',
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
        rows = db.execute('''SELECT id,name,provider,region,status,last_seen_at,runtime_seen_at,
            CASE WHEN heartbeat_token_hash IS NULL OR heartbeat_token_hash='' THEN 0 ELSE 1 END
            AS heartbeat_configured
            FROM android_instances ORDER BY created_at,name''').fetchall()
    instances = []
    for row in rows:
        item = dict(row)
        item['heartbeat_configured'] = bool(item['heartbeat_configured'])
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
    for item in instances:
        counts[item['health']] = counts.get(item['health'], 0) + 1
    return {'stale_after_seconds': stale_after_seconds, 'total': len(instances),
            'counts': counts, 'instances': instances}


@app.get('/api/dashboard/summary')
def dashboard_summary():
    """Return one compact, read-only overview for the fleet dashboard."""
    with connect() as db:
        account_rows = db.execute(
            "SELECT status, COUNT(*) AS amount FROM accounts GROUP BY status"
        ).fetchall()
        instance_rows = db.execute(
            "SELECT status, COUNT(*) AS amount FROM android_instances GROUP BY status"
        ).fetchall()
        assignment_count = db.execute(
            "SELECT COUNT(*) FROM assignments WHERE released_at IS NULL"
        ).fetchone()[0]
        available_accounts = db.execute("""
            SELECT COUNT(*) FROM accounts ac
            WHERE ac.status='active'
              AND NOT EXISTS (
                SELECT 1 FROM assignments a
                WHERE a.account_id=ac.id AND a.released_at IS NULL
              )
        """).fetchone()[0]
        available_instances = db.execute("""
            SELECT COUNT(*) FROM android_instances i
            WHERE i.status='online'
              AND NOT EXISTS (
                SELECT 1 FROM assignments a
                WHERE a.instance_id=i.id AND a.released_at IS NULL
              )
        """).fetchone()[0]
    return {
        'accounts': {
            'total': sum(row['amount'] for row in account_rows),
            'by_status': {row['status']: row['amount'] for row in account_rows},
            'available_for_assignment': available_accounts,
        },
        'instances': {
            'total': sum(row['amount'] for row in instance_rows),
            'by_status': {row['status']: row['amount'] for row in instance_rows},
            'available_for_assignment': available_instances,
        },
        'assignments': {'active': assignment_count},
        'fleet': get_scheduler().snapshot(),
        'generated_at': now(),
    }


@app.post('/api/assignments', status_code=status.HTTP_201_CREATED)
def assign_account(payload: AssignmentCreate, request: Request):
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        account = db.execute('SELECT id,status FROM accounts WHERE id=? AND workspace_id=?', (payload.account_id, workspace_id)).fetchone()
        if not account:
            raise HTTPException(404, 'Account not found')
        if account['status'] != 'active':
            raise HTTPException(409, 'Only active accounts can be assigned')
        instance = db.execute('SELECT id,status FROM android_instances WHERE id=? AND workspace_id=?',
                                (payload.instance_id, workspace_id)).fetchone()
        if not instance:
            raise HTTPException(404, 'Android instance not found')
        if instance['status'] != 'online':
            raise HTTPException(409, 'Only online Android instances can receive new assignments')
        active_conflict = db.execute(
            'SELECT id FROM assignments WHERE workspace_id=? AND released_at IS NULL '
            'AND (account_id=? OR instance_id=?) LIMIT 1',
            (workspace_id, payload.account_id, payload.instance_id)
        ).fetchone()
        if active_conflict:
            raise HTTPException(409, 'Account or instance already has an active assignment')
        try:
            # Provision the persistent runtime profile before recording the assignment.
            # enqueue() is idempotent for an existing profile in the same workspace.
            get_scheduler().enqueue(
                payload.instance_id, 'android', workspace_id=workspace_id
            )
        except ValueError as exc:
            raise HTTPException(409, f'Android runtime profile could not be queued: {exc}') from exc
        try:
            assignment_id = str(uuid4())
            db.execute('INSERT INTO assignments(id,account_id,instance_id,assigned_at,workspace_id) VALUES(?,?,?,?,?)',
                       (assignment_id, payload.account_id, payload.instance_id, now(), workspace_id))
        except IntegrityError as exc:
            raise HTTPException(409, 'Account or instance already has an active assignment') from exc
    return {'id': assignment_id, 'account_id': payload.account_id, 'instance_id': payload.instance_id, 'status': 'assigned'}

def _assignment_runtime_view(rows, workspace_id: str):
    scheduler_instance = get_scheduler()
    result = []
    for row in rows:
        item = dict(row)
        item['runtime_profile'] = scheduler_instance.profile_status(
            item['instance_id'], workspace_id
        )
        result.append(item)
    return result


@app.get('/api/assignments')
def list_assignments(request: Request):
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
          a.instance_id,i.name AS instance_name,i.status AS instance_status,
          i.last_seen_at AS instance_last_seen_at,a.assigned_at,a.released_at
          FROM assignments a JOIN accounts ac ON ac.id=a.account_id
          JOIN android_instances i ON i.id=a.instance_id
          WHERE a.released_at IS NULL AND a.workspace_id=? ORDER BY a.assigned_at''', (workspace_id,)).fetchall()
    return _assignment_runtime_view(rows, workspace_id)


@app.post('/api/assignments/{assignment_id}/release')
def release_assignment(assignment_id: str, request: Request):
    """Release an active account-to-instance assignment while retaining its history."""
    released_at = now()
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        cursor = db.execute('''UPDATE assignments SET released_at=?
            WHERE id=? AND workspace_id=? AND released_at IS NULL''', (released_at, assignment_id, workspace_id))
        if cursor.rowcount == 0:
            exists = db.execute('SELECT id FROM assignments WHERE id=? AND workspace_id=?', (assignment_id, workspace_id)).fetchone()
            if not exists:
                raise HTTPException(404, 'Assignment not found')
            raise HTTPException(409, 'Assignment has already been released')
        row = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,i.status AS instance_status,
            i.last_seen_at AS instance_last_seen_at,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id WHERE a.id=? AND a.workspace_id=?''',
            (assignment_id, workspace_id)).fetchone()
    return dict(row)


@app.get('/api/assignments/history')
def assignment_history(request: Request, limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        rows = db.execute('''SELECT a.id,a.account_id,ac.label AS account_label,
            a.instance_id,i.name AS instance_name,i.status AS instance_status,
            i.last_seen_at AS instance_last_seen_at,a.assigned_at,a.released_at
            FROM assignments a JOIN accounts ac ON ac.id=a.account_id
            JOIN android_instances i ON i.id=a.instance_id
            WHERE a.workspace_id=? ORDER BY a.assigned_at DESC LIMIT ?''',
            (workspace_id, limit)).fetchall()
    return _assignment_runtime_view(rows, workspace_id)

@app.post('/api/activity', status_code=status.HTTP_201_CREATED)
def create_activity(payload: ActivityCreate, request: Request):
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        if not db.execute('SELECT id FROM accounts WHERE id=? AND workspace_id=?', (payload.account_id, workspace_id)).fetchone():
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
            'workspace_id': workspace_id,
        }
        db.execute('''INSERT INTO account_activity
            (id,account_id,activity_type,amount,details,occurred_at,created_at,workspace_id)
            VALUES(:id,:account_id,:activity_type,:amount,:details,:occurred_at,:created_at,:workspace_id)''', record)
    return record

@app.get('/api/activity')
def list_activity(request: Request, account_id: str | None = None, limit: int = 100):
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        if account_id:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id WHERE x.account_id=? AND x.workspace_id=?
                ORDER BY x.occurred_at DESC LIMIT ?''', (account_id, workspace_id, limit)).fetchall()
        else:
            rows = db.execute('''SELECT x.*,a.label AS account_label FROM account_activity x
                JOIN accounts a ON a.id=x.account_id WHERE x.workspace_id=?
                ORDER BY x.occurred_at DESC LIMIT ?''', (workspace_id, limit)).fetchall()
    return [dict(row) for row in rows]


@app.get('/api/activity/summary')
def activity_summary(request: Request, account_id: str | None = None, activity_type: str | None = None):
    """Return workspace-scoped aggregate activity totals."""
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
    with connect() as db:
        workspace_id = request_workspace_id(request, db)
        filters.append('x.workspace_id=?')
        params.append(workspace_id)
        where = 'WHERE ' + ' AND '.join(filters)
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


class RuntimeHostRegister(BaseModel):
    host_id: str = Field(min_length=1, max_length=120)
    platform: str = Field(min_length=1, max_length=40)
    cpu_slots: int = Field(ge=0, le=4096)
    memory_mb: int = Field(ge=0, le=2_000_000)
    storage_mb: int = Field(ge=0, le=10_000_000)
    max_instances: int = Field(ge=0, le=500)
    readiness_status: Literal['ready', 'blocked', 'unknown'] = 'unknown'
    readiness_blockers: list[str] = Field(default_factory=list, max_length=30)


class RuntimeHostAgentOwnership(BaseModel):
    owner_token: str = Field(min_length=20, max_length=200)
    ttl_seconds: int = Field(default=30, ge=5, le=300)


class RuntimeHostAgentRelease(BaseModel):
    owner_token: str = Field(min_length=20, max_length=200)


class RuntimeHostEnrollment(BaseModel):
    host_id: str = Field(min_length=1, max_length=120)
    enrollment_code: str = Field(min_length=20, max_length=200)


class RuntimeInstanceEnqueue(BaseModel):
    instance_id: str = Field(min_length=1, max_length=120)
    platform: str = Field(min_length=1, max_length=40)
    cpu_slots: int = Field(default=1, ge=1, le=4096)
    memory_mb: int = Field(default=1024, ge=1, le=2_000_000)
    storage_mb: int = Field(default=0, ge=0, le=10_000_000)

class WorkspaceRuntimeLimits(BaseModel):
    max_profiles: int | None = Field(default=None, ge=0)
    max_active: int | None = Field(default=None, ge=0)


@app.post('/api/admin/runtime/hosts/{host_id}/enrollment-code')
def create_runtime_host_enrollment_code(host_id: str, request: Request):
    """Issue a short-lived, one-use code for enrolling one named runtime host."""
    if getattr(request.state, 'auth_kind', None) != 'admin':
        raise HTTPException(403, 'Fleet administrator access is required.')
    code = secrets.token_urlsafe(32)
    timestamp = datetime.now(timezone.utc)
    created_at = timestamp.isoformat()
    expires_at = (timestamp.replace(microsecond=0) + timedelta(minutes=30)).isoformat()
    with connect() as db:
        db.execute(
            '''UPDATE runtime_host_enrollments SET revoked_at=?
               WHERE host_id=? AND consumed_at IS NULL AND revoked_at IS NULL''',
            (created_at, host_id),
        )
        db.execute(
            '''INSERT INTO runtime_host_enrollments
               (id,host_id,code_hash,created_at,expires_at,consumed_at,revoked_at)
               VALUES(?,?,?,?,?,NULL,NULL)''',
            (str(uuid4()), host_id, hashlib.sha256(code.encode('utf-8')).hexdigest(),
             created_at, expires_at),
        )
    return {'host_id': host_id, 'enrollment_code': code, 'expires_at': expires_at}


@app.post('/api/runtime/hosts/enroll')
def enroll_runtime_host(payload: RuntimeHostEnrollment):
    """Atomically consume a one-use enrollment code and issue a host-scoped credential."""
    code_hash = hashlib.sha256(payload.enrollment_code.encode('utf-8')).hexdigest()
    timestamp = now()
    with connect() as db:
        cursor = db.execute(
            '''UPDATE runtime_host_enrollments SET consumed_at=?
               WHERE host_id=? AND code_hash=? AND consumed_at IS NULL
               AND revoked_at IS NULL AND expires_at>?''',
            (timestamp, payload.host_id, code_hash, timestamp),
        )
        if cursor.rowcount != 1:
            raise HTTPException(401, 'Enrollment code is invalid, expired, revoked, or already used.')
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
        db.execute(
            '''INSERT INTO runtime_host_credentials(host_id,token_hash,created_at,revoked_at)
               VALUES(?,?,?,NULL)
               ON CONFLICT(host_id) DO UPDATE SET token_hash=excluded.token_hash,
               created_at=excluded.created_at, revoked_at=NULL''',
            (payload.host_id, token_hash, timestamp),
        )
    return {'host_id': payload.host_id, 'host_token': token}


@app.post('/api/runtime/hosts/{host_id}/credential')
def issue_runtime_host_credential(host_id: str, request: Request):
    """Create or rotate a host-scoped bearer token; raw token is returned once."""
    if getattr(request.state, 'auth_kind', None) != 'admin':
        raise HTTPException(403, 'Fleet administrator access is required.')
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with connect() as db:
        db.execute('''INSERT INTO runtime_host_credentials(host_id,token_hash,created_at,revoked_at)
            VALUES(?,?,?,NULL)
            ON CONFLICT(host_id) DO UPDATE SET token_hash=excluded.token_hash,
            created_at=excluded.created_at, revoked_at=NULL''',
            (host_id, token_hash, now()))
    return {'host_id': host_id, 'host_token': token}


@app.delete('/api/runtime/hosts/{host_id}/credential')
def revoke_runtime_host_credential(host_id: str, request: Request):
    if getattr(request.state, 'auth_kind', None) != 'admin':
        raise HTTPException(403, 'Fleet administrator access is required.')
    with connect() as db:
        cursor = db.execute('UPDATE runtime_host_credentials SET revoked_at=? WHERE host_id=? AND revoked_at IS NULL',
                            (now(), host_id))
    if not cursor.rowcount:
        raise HTTPException(404, 'Active host credential not found')
    return {'host_id': host_id, 'revoked': True}


@app.put('/api/workspaces/{workspace_id}/runtime-limits')
def set_player_workspace_runtime_limits(
    workspace_id: str, payload: WorkspaceRuntimeLimits, request: Request
):
    """Allow workspace owners/admins to manage their own optional quotas."""
    user_id = getattr(request.state, 'user_id', None)
    if not user_id:
        raise HTTPException(403, 'This endpoint requires a player login token.')
    if not payload.model_fields_set:
        raise HTTPException(422, 'Set at least one workspace limit.')
    with connect() as db:
        _require_workspace_role(db, workspace_id, user_id, ('owner', 'admin'))
    current = get_scheduler().workspace_usage(workspace_id)
    max_profiles = (
        payload.max_profiles if 'max_profiles' in payload.model_fields_set
        else current['max_profiles']
    )
    max_active = (
        payload.max_active if 'max_active' in payload.model_fields_set
        else current['max_active']
    )
    get_scheduler().set_workspace_limits(
        workspace_id, max_profiles=max_profiles, max_active=max_active,
    )
    return {
        'workspace_id': workspace_id,
        **get_scheduler().workspace_usage(workspace_id),
        'updated': True,
    }


@app.put('/api/admin/workspaces/{workspace_id}/runtime-limits')
def set_workspace_runtime_limits(workspace_id: str, payload: WorkspaceRuntimeLimits, request: Request):
    """Set workspace quotas; fleet administrators only."""
    if getattr(request.state, 'auth_kind', None) != 'admin':
        raise HTTPException(403, 'Fleet administrator access is required.')
    if not payload.model_fields_set:
        raise HTTPException(422, 'Set at least one workspace limit.')
    current = get_scheduler().workspace_usage(workspace_id)
    max_profiles = (
        payload.max_profiles if 'max_profiles' in payload.model_fields_set
        else current['max_profiles']
    )
    max_active = (
        payload.max_active if 'max_active' in payload.model_fields_set
        else current['max_active']
    )
    get_scheduler().set_workspace_limits(
        workspace_id, max_profiles=max_profiles, max_active=max_active,
    )
    return {
        'workspace_id': workspace_id,
        **get_scheduler().workspace_usage(workspace_id),
        'updated': True,
    }


@app.get('/api/runtime/capacity-estimate')
def runtime_capacity_estimate(platform: str = "android", cpu_slots: int = 1,
                              memory_mb: int = 1024, storage_mb: int = 0):
    """Estimate additional slots from healthy hosts for a stated guest profile."""
    try:
        return get_scheduler().estimate_capacity(
            platform, cpu_slots, memory_mb, storage_mb
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/runtime/scheduler')
def runtime_scheduler_snapshot():
    """Expose queued/starting/running counts and registered runtime hosts."""
    return get_scheduler().snapshot()


@app.get('/api/tasks/queue')
def task_queue_status(state: str | None = None, limit: int = 100):
    """Return bounded operator-facing nest task status without inventory payloads."""
    if limit < 1 or limit > 500:
        raise HTTPException(422, 'limit must be between 1 and 500')
    if state is not None and state not in {'queued', 'dispatched', 'needs_review', 'completed', 'blocked', 'cancelled'}:
        raise HTTPException(422, 'Unsupported task state')
    if nest_task_queue is None:
        raise HTTPException(503, 'Nest task queue has not initialized')
    return {'counts': nest_task_queue.snapshot(),
            'tasks': nest_task_queue.list_tasks(state=state, limit=limit)}


@app.get('/api/runtime/active-instances')
def runtime_active_instances():
    """List running guests with valid leases on recently seen hosts."""
    return {'instances': get_scheduler().active_instances()}


@app.post('/api/runtime/hosts', status_code=status.HTTP_201_CREATED)
def register_runtime_host(payload: RuntimeHostRegister, request: Request):
    """Register measured host capacity; registration does not launch guests."""
    if getattr(request.state, 'auth_kind', None) != 'admin':
        raise HTTPException(403, 'Fleet administrator access is required.')
    if any(len(item) > 300 for item in payload.readiness_blockers):
        raise HTTPException(422, 'Readiness blocker messages must be 300 characters or fewer')
    if payload.readiness_status == 'blocked' and any((
        payload.cpu_slots, payload.memory_mb, payload.storage_mb, payload.max_instances
    )):
        raise HTTPException(422, 'Blocked hosts must register zero schedulable resources')
    get_scheduler().register_host(HostCapacity(**payload.model_dump()))
    return {'host_id': payload.host_id, 'registered': True}


@app.post('/api/runtime/hosts/{host_id}/register', status_code=status.HTTP_201_CREATED)
def register_runtime_host_scoped(host_id: str, payload: RuntimeHostRegister):
    """Register capacity through a host-scoped credential, bound to its own ID."""
    if payload.host_id != host_id:
        raise HTTPException(403, 'Host credential cannot register a different host')
    if any(len(item) > 300 for item in payload.readiness_blockers):
        raise HTTPException(422, 'Readiness blocker messages must be 300 characters or fewer')
    if payload.readiness_status == 'blocked' and any((
        payload.cpu_slots, payload.memory_mb, payload.storage_mb, payload.max_instances
    )):
        raise HTTPException(422, 'Blocked hosts must register zero schedulable resources')
    get_scheduler().register_host(HostCapacity(**payload.model_dump()))
    return {'host_id': host_id, 'registered': True}


@app.post('/api/runtime/hosts/{host_id}/heartbeat')
def runtime_host_heartbeat(host_id: str):
    if not get_scheduler().heartbeat(host_id):
        raise HTTPException(404, 'Runtime host not found or disabled')
    return {'host_id': host_id, 'received': True}


@app.post('/api/runtime/hosts/{host_id}/ownership/acquire')
def acquire_runtime_host_agent_ownership(
    request: Request, host_id: str, payload: RuntimeHostAgentOwnership,
):
    if getattr(request.state, 'runtime_host_id', None) != host_id:
        raise HTTPException(403, 'Host credential cannot acquire ownership for another host.')
    acquired = get_scheduler().acquire_host_agent_ownership(
        host_id, payload.owner_token, payload.ttl_seconds,
    )
    return {'host_id': host_id, 'acquired': acquired}


@app.post('/api/runtime/hosts/{host_id}/ownership/release')
def release_runtime_host_agent_ownership(
    request: Request, host_id: str, payload: RuntimeHostAgentRelease,
):
    if getattr(request.state, 'runtime_host_id', None) != host_id:
        raise HTTPException(403, 'Host credential cannot release ownership for another host.')
    released = get_scheduler().release_host_agent_ownership(
        host_id, payload.owner_token,
    )
    return {'host_id': host_id, 'released': released}


@app.get('/api/runtime/hosts/{host_id}/leases')
def runtime_host_leases(request: Request, host_id: str):
    """Return only this authenticated host's live leases for safe agent recovery."""
    authenticated_host = getattr(request.state, 'runtime_host_id', None)
    if authenticated_host != host_id:
        raise HTTPException(403, 'Host credential cannot inspect another host leases')
    return {'host_id': host_id, 'leases': get_scheduler().leases_for_host(host_id)}


@app.post('/api/runtime/instances/queue', status_code=status.HTTP_202_ACCEPTED)
def queue_runtime_instance(payload: RuntimeInstanceEnqueue, request: Request):
    """Queue a desired guest profile under its owning workspace."""
    with connect() as db:
        user_id = getattr(request.state, 'user_id', None)
        registered = db.execute(
            'SELECT workspace_id FROM android_instances WHERE id=?',
            (payload.instance_id,)
        ).fetchone()
        if user_id:
            workspace_id = request_workspace_id(request, db)
            if not registered or registered['workspace_id'] != workspace_id:
                raise HTTPException(404, 'Android instance not found in the selected workspace.')
        else:
            workspace_id = registered['workspace_id'] if registered else 'default'
    get_scheduler().enqueue(**payload.model_dump(), workspace_id=workspace_id)
    return {'instance_id': payload.instance_id, 'workspace_id': workspace_id, 'state': 'queued'}


@app.post('/api/runtime/hosts/{host_id}/claim')
def claim_runtime_host_work(request: Request, host_id: str, limit: int = 1):
    """Let a host claim work only for itself; fleet-wide dispatch remains admin-only."""
    if getattr(request.state, 'auth_kind', None) != 'runtime_host' or getattr(request.state, 'runtime_host_id', None) != host_id:
        raise HTTPException(403, 'Host credential cannot claim work for another host.')
    maximum = get_scheduler().active_limit
    if limit < 1 or limit > maximum:
        raise HTTPException(422, f'limit must be between 1 and {maximum}')
    return {'assignments': get_scheduler().schedule(limit=limit, host_id=host_id)}


@app.post('/api/runtime/schedule')
def schedule_runtime_instances(request: Request, limit: int = 1, host_id: str | None = None):
    if getattr(request.state, 'auth_kind', None) != 'admin':
        raise HTTPException(403, 'Fleet administrator access is required.')
    maximum = get_scheduler().active_limit
    if limit < 1 or limit > maximum:
        raise HTTPException(422, f'limit must be between 1 and {maximum}')
    if host_id is not None and not host_id.strip():
        raise HTTPException(422, 'host_id cannot be blank')
    return {'assignments': get_scheduler().schedule(limit=limit, host_id=host_id)}


@app.post('/api/runtime/instances/{instance_id}/started')
def acknowledge_runtime_instance_started(request: Request, instance_id: str, lease_token: str = Header(..., alias='X-Monkey-Lease')):
    if not get_scheduler().acknowledge_started(instance_id, lease_token, getattr(request.state, 'runtime_host_id', None)):
        raise HTTPException(409, 'Lease is invalid, expired, or no longer starting')
    return {'instance_id': instance_id, 'state': 'running'}


@app.post('/api/runtime/instances/{instance_id}/heartbeat')
def runtime_instance_heartbeat(request: Request, instance_id: str, lease_token: str = Header(..., alias='X-Monkey-Lease')):
    """Renew a guest lease so a healthy running emulator is not duplicated."""
    if not get_scheduler().renew_lease(instance_id, lease_token, getattr(request.state, 'runtime_host_id', None)):
        raise HTTPException(409, 'Lease is invalid or expired')
    return {'instance_id': instance_id, 'lease_renewed': True}


@app.post('/api/runtime/instances/{instance_id}/release')
def release_runtime_instance(request: Request, instance_id: str, error: str | None = None,
                              lease_token: str = Header(..., alias='X-Monkey-Lease')):
    if not get_scheduler().release(instance_id, lease_token, error, getattr(request.state, 'runtime_host_id', None)):
        raise HTTPException(409, 'Lease is invalid or instance is not active')
    return {'instance_id': instance_id, 'state': 'queued' if error else 'stopped'}



class ScreenRequestCreate(BaseModel):
    host_id: str = Field(min_length=1, max_length=120)
    instance_id: str = Field(min_length=1, max_length=160)
    ttl_seconds: int = Field(default=30, ge=1, le=120)


class ScreenRequestComplete(BaseModel):
    png_base64: str = Field(min_length=1, max_length=16 * 1024 * 1024)
    width: int = Field(ge=1, le=8192)
    height: int = Field(ge=1, le=8192)
    captured_at: str = Field(min_length=1, max_length=64)


class ScreenRequestFailure(BaseModel):
    error: str = Field(default='capture failed', max_length=200)


def get_screen_relay() -> ScreenRelay:
    if screen_relay is None:
        raise HTTPException(503, 'Screen relay has not initialized')
    return screen_relay


@app.post('/api/runtime/screens', status_code=status.HTTP_202_ACCEPTED)
def create_screen_request(payload: ScreenRequestCreate):
    # Only issue captures for a currently leased guest on the requested host.
    # This prevents stale dashboard selections from filling the relay queue.
    active = get_scheduler().active_instances()
    match = next((item for item in active
                  if item.get('instance_id') == payload.instance_id
                  and item.get('host_id') == payload.host_id), None)
    if match is None:
        raise HTTPException(
            409,
            'Screenshot target is not currently running on that healthy host; refresh running-nest discovery'
        )
    try:
        return get_screen_relay().create(
            payload.host_id, payload.instance_id, payload.ttl_seconds
        )
    except ValueError as exc:
        detail = str(exc)
        code = 429 if 'queue is full' in detail else 422
        raise HTTPException(code, detail) from exc


@app.get('/api/runtime/screens/{request_id}')
def get_screen_request(request_id: str):
    result = get_screen_relay().get(request_id)
    if result is None:
        raise HTTPException(404, 'Screen request not found')
    if result.get('state') == 'completed' and result.get('png') is not None:
        import base64
        result['png_base64'] = base64.b64encode(result.pop('png')).decode('ascii')
    return result


@app.get('/api/runtime/hosts/{host_id}/screen-requests/next')
def claim_host_screen_request(request: Request, host_id: str):
    if getattr(request.state, 'runtime_host_id', None) != host_id:
        raise HTTPException(403, 'Host credential does not match request host')
    return {'request': get_screen_relay().claim_next(host_id)}


@app.post('/api/runtime/hosts/{host_id}/screen-requests/{request_id}/complete')
def complete_host_screen_request(request: Request, host_id: str, request_id: str,
                                  payload: ScreenRequestComplete):
    if getattr(request.state, 'runtime_host_id', None) != host_id:
        raise HTTPException(403, 'Host credential does not match request host')
    import base64
    try:
        png = base64.b64decode(payload.png_base64, validate=True)
        saved = get_screen_relay().complete(
            host_id, request_id, png, payload.width, payload.height, payload.captured_at
        )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, 'Invalid screenshot result') from exc
    if not saved:
        raise HTTPException(409, 'Request is expired or not owned by this host')
    return {'request_id': request_id, 'state': 'completed'}


@app.post('/api/runtime/hosts/{host_id}/screen-requests/{request_id}/fail')
def fail_host_screen_request(request: Request, host_id: str, request_id: str,
                             payload: ScreenRequestFailure):
    if getattr(request.state, 'runtime_host_id', None) != host_id:
        raise HTTPException(403, 'Host credential does not match request host')
    if not get_screen_relay().fail(host_id, request_id, payload.error):
        raise HTTPException(409, 'Request is expired or not owned by this host')
    return {'request_id': request_id, 'state': 'failed'}


@app.post('/api/runtime/profiles/{instance_id}/pause')
def pause_runtime_profile(instance_id: str):
    try:
        changed = get_scheduler().set_profile_paused(instance_id, True)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if not changed:
        raise HTTPException(409, 'Profile not found or not queued; active guests are not interrupted')
    return {'instance_id': instance_id, 'paused': True}


@app.post('/api/runtime/profiles/{instance_id}/resume')
def resume_runtime_profile(instance_id: str):
    try:
        changed = get_scheduler().set_profile_paused(instance_id, False)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if not changed:
        raise HTTPException(409, 'Profile not found or not queued')
    return {'instance_id': instance_id, 'paused': False}


@app.post('/api/runtime/profiles/{instance_id}/retry')
def retry_runtime_profile(instance_id: str):
    try:
        changed = get_scheduler().retry_profile_now(instance_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if not changed:
        raise HTTPException(409, 'Profile is not queued, is paused, or does not exist')
    return {'instance_id': instance_id, 'retry_cooldown_cleared': True}


@app.post('/api/runtime/maintenance/orphans/{instance_id}/recover')
def recover_orphaned_runtime_instance(instance_id: str, host_id: str,
                                      host_confirmed_stopped: bool = False):
    """Admin-only recovery; never requeue a possibly live guest automatically."""
    try:
        recovered = get_scheduler().recover_orphaned(
            instance_id, host_id, host_confirmed_stopped
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if not recovered:
        raise HTTPException(409, 'Orphan not found or former host does not match')
    return {'instance_id': instance_id, 'state': 'queued', 'recovered_from_host': host_id}


@app.post('/api/runtime/maintenance/reap-expired')
def reap_expired_runtime_leases():
    return {'requeued': get_scheduler().reap_expired_leases()}


# Keep the dashboard mount last so it cannot shadow API routes.
app.mount('/', StaticFiles(directory=Path(__file__).parent / 'static', html=True), name='dashboard')

"""Authenticated API routes for provider-backed Android instance lifecycle."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .docker_android_provider import DockerAndroidProvider
from .instance_pool import InstancePoolPolicy, PoolSnapshot
from .database import connect
from .provider_service import ProviderLifecycleService
from .screen_observation import ScreenObservationError, observe_screenshot
from .providers import (
    AndroidProvider,
    ProviderError,
    ProviderNotConfigured,
    ProviderRegistry,
)

router = APIRouter()
provider_registry = ProviderRegistry()
provider_lifecycle = ProviderLifecycleService(provider_registry)


def _is_docker_android_provider(name: str) -> bool:
    """Match both the default provider name and named Docker contexts."""
    return name == "docker-android" or name.startswith("docker-android-")


def register_provider(provider: AndroidProvider) -> None:
    """Register a real adapter during application startup."""
    provider_registry.register(provider)


def configure_providers_from_environment() -> None:
    """Register one or more explicitly configured Docker/KVM emulator hosts.

    Docker contexts are configured by the operator with the Docker CLI and may
    point at separate Linux hosts. Each context gets an independent provider
    identity and per-host capacity ceiling.
    """
    enabled = os.getenv("MONKEY_BOT_ENABLE_DOCKER_ANDROID", "").strip().lower()
    if enabled not in {"1", "true", "yes"}:
        return
    contexts = [
        item.strip() for item in os.getenv(
            "MONKEY_BOT_DOCKER_ANDROID_CONTEXTS", ""
        ).split(",") if item.strip()
    ]
    if not contexts:
        if "docker-android" not in provider_registry.names():
            register_provider(DockerAndroidProvider())
        return
    for context in contexts:
        provider_name = f"docker-android-{context}"
        if provider_name not in provider_registry.names():
            register_provider(DockerAndroidProvider(
                docker_context=context, provider_name=provider_name
            ))


configure_providers_from_environment()


class LaunchAppRequest(BaseModel):
    package_name: str = Field(min_length=3, max_length=160, pattern=r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")


class VerifyAppRequest(BaseModel):
    package_name: str = Field(min_length=3, max_length=160, pattern=r"^[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)+$")


class HostHeartbeatRequest(BaseModel):
    provider_name: str = Field(min_length=1, max_length=80)
    status: str = Field(default="online", pattern="^(online|degraded|offline)$")
    cpu_count: int | None = Field(default=None, ge=1, le=4096)
    memory_total_mb: int | None = Field(default=None, ge=1)
    memory_available_mb: int | None = Field(default=None, ge=0)
    disk_total_mb: int | None = Field(default=None, ge=1)
    disk_available_mb: int | None = Field(default=None, ge=0)
    kvm_available: bool = False
    docker_available: bool = False
    active_containers: int = Field(default=0, ge=0, le=10000)
    details: dict = Field(default_factory=dict)


class ProvisionRequest(BaseModel):
    provider_name: str = Field(min_length=1, max_length=80)
    region: str | None = Field(default=None, max_length=80)


class ProvisionBatchRequest(BaseModel):
    instance_ids: list[str] = Field(min_length=1, max_length=5)
    provider_name: str = Field(min_length=1, max_length=80)
    region: str | None = Field(default=None, max_length=80)


@router.get("/api/providers")
def list_providers():
    providers = []
    for name in provider_registry.names():
        provider = provider_registry.get(name)
        capabilities = provider.capabilities
        providers.append({
            "name": name,
            "persistent_instances": capabilities.persistent_instances,
            "start_stop": capabilities.start_stop,
            "snapshots": capabilities.snapshots,
            "maximum_instances": capabilities.maximum_instances,
        })
    return {"providers": providers}


def _select_provider_with_capacity():
    """Choose the least-loaded configured real provider with known free slots."""
    with connect() as db:
        counts = {
            row["provider_name"]: row["resource_count"]
            for row in db.execute(
                "SELECT provider_name,COUNT(*) AS resource_count "
                "FROM provider_resources GROUP BY provider_name"
            ).fetchall()
        }
        host_reports = {
            row["provider_name"]: dict(row)
            for row in db.execute(
                "SELECT provider_name,status,reported_at,kvm_available,docker_available "
                "FROM provider_host_reports"
            ).fetchall()
        }
    now = datetime.now(timezone.utc)
    candidates = []
    for name in provider_registry.names():
        provider = provider_registry.get(name)
        capabilities = provider.capabilities
        limit = capabilities.maximum_instances
        if (
            not capabilities.persistent_instances
            or limit is None
            or limit < 1
        ):
            continue
        report = host_reports.get(name)
        # Docker/KVM hosts must prove fresh health before automatic placement.
        # Other provider adapters retain compatibility unless they opt into
        # reporting; any existing report that is stale/degraded is disqualifying.
        if _is_docker_android_provider(name) and report is None:
            continue
        if report is not None:
            try:
                age = (now - datetime.fromisoformat(report["reported_at"])).total_seconds()
            except (TypeError, ValueError):
                continue
            if (
                age < 0 or age > 90 or report["status"] != "online"
                or not report["kvm_available"] or not report["docker_available"]
            ):
                continue
        used = counts.get(name, 0)
        live_counter = getattr(provider, "_managed_container_count", None)
        if callable(live_counter):
            try:
                used = live_counter()
            except ProviderError:
                # Never allocate to a host whose existing resource count is unknown.
                continue
        if used < limit:
            candidates.append((used / limit, used, name, provider))
    if not candidates:
        raise HTTPException(
            409,
            "No configured real emulator host has verified free provider capacity",
        )
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[0][3]


def _raise_provider_http_error(exc: ProviderError) -> None:
    if isinstance(exc, ProviderNotConfigured):
        raise HTTPException(503, str(exc)) from exc
    raise HTTPException(409, str(exc)) from exc


@router.get("/api/provider-host-status")
def get_provider_host_status():
    """Expose host preflight facts when the selected adapter supports them."""
    hosts = []
    for name in provider_registry.names():
        provider = provider_registry.get(name)
        status_reader = getattr(provider, "host_status", None)
        if callable(status_reader):
            hosts.append(status_reader())
    return {
        "hosts": hosts,
        "message": (
            "No host diagnostics are available. Enable the Docker Android provider "
            "on its Linux Docker/KVM host to report preflight status."
            if not hosts else None
        ),
    }


@router.post("/api/provider-hosts/heartbeat")
def report_provider_host_heartbeat(payload: HostHeartbeatRequest):
    """Persist a signed-in host agent's latest capacity and readiness report."""
    try:
        provider = provider_registry.get(payload.provider_name)
    except ProviderError as exc:
        _raise_provider_http_error(exc)
    if payload.memory_available_mb is not None and payload.memory_total_mb is not None:
        if payload.memory_available_mb > payload.memory_total_mb:
            raise HTTPException(422, "Available memory cannot exceed total memory")
    if payload.disk_available_mb is not None and payload.disk_total_mb is not None:
        if payload.disk_available_mb > payload.disk_total_mb:
            raise HTTPException(422, "Available disk cannot exceed total disk")
    if len(json.dumps(payload.details, default=str)) > 4000:
        raise HTTPException(422, "Host details must not exceed 4000 serialized characters")
    reported_at = datetime.now(timezone.utc).isoformat()
    with connect() as db:
        db.execute(
            """INSERT INTO provider_host_reports
               (provider_name,status,reported_at,cpu_count,memory_total_mb,
                memory_available_mb,disk_total_mb,disk_available_mb,kvm_available,
                docker_available,active_containers,details_json)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(provider_name) DO UPDATE SET
                status=excluded.status,reported_at=excluded.reported_at,
                cpu_count=excluded.cpu_count,memory_total_mb=excluded.memory_total_mb,
                memory_available_mb=excluded.memory_available_mb,
                disk_total_mb=excluded.disk_total_mb,
                disk_available_mb=excluded.disk_available_mb,
                kvm_available=excluded.kvm_available,
                docker_available=excluded.docker_available,
                active_containers=excluded.active_containers,
                details_json=excluded.details_json""",
            (
                provider.name, payload.status, reported_at, payload.cpu_count,
                payload.memory_total_mb, payload.memory_available_mb,
                payload.disk_total_mb, payload.disk_available_mb,
                int(payload.kvm_available), int(payload.docker_available),
                payload.active_containers, json.dumps(payload.details, default=str),
            ),
        )
    return {"provider_name": provider.name, "accepted": True, "reported_at": reported_at}


@router.get("/api/provider-hosts")
def list_provider_host_reports():
    """List registered hosts and mark heartbeat reports older than 90 seconds stale."""
    now = datetime.now(timezone.utc)
    with connect() as db:
        rows = db.execute(
            "SELECT * FROM provider_host_reports ORDER BY provider_name"
        ).fetchall()
    reports = []
    for row in rows:
        item = dict(row)
        try:
            age = int((now - datetime.fromisoformat(row["reported_at"])).total_seconds())
        except (TypeError, ValueError):
            age = None
        item["age_seconds"] = age
        item["fresh"] = age is not None and 0 <= age <= 90
        item["effective_status"] = (
            row["status"] if item["fresh"] else "stale"
        )
        item["details"] = json.loads(item.pop("details_json") or "{}")
        reports.append(item)
    return {"hosts": reports, "heartbeat_stale_after_seconds": 90}


@router.get("/api/providers/capacity")
def list_provider_capacity():
    """Report persisted fleet allocation and live Docker-host slot counts."""
    with connect() as db:
        rows = db.execute(
            "SELECT provider_name,COUNT(*) AS persisted_resources "
            "FROM provider_resources GROUP BY provider_name"
        ).fetchall()
        report_rows = db.execute(
            "SELECT provider_name,status,reported_at,kvm_available,docker_available,"
            "cpu_count,memory_total_mb,memory_available_mb,disk_total_mb,"
            "disk_available_mb,active_containers "
            "FROM provider_host_reports"
        ).fetchall()
    persisted = {row["provider_name"]: row["persisted_resources"] for row in rows}
    reports = {row["provider_name"]: dict(row) for row in report_rows}
    now = datetime.now(timezone.utc)
    with connect() as db:
        fleet_resources = db.execute(
            "SELECT COUNT(*) FROM provider_resources WHERE simulated=0"
        ).fetchone()[0]
        fleet_reservations = db.execute(
            """SELECT COUNT(*) FROM android_instances i
               WHERE i.status='provisioning' AND i.provider IS NOT NULL
               AND NOT EXISTS (
                 SELECT 1 FROM provider_resources p WHERE p.instance_id=i.id
               )"""
        ).fetchone()[0]
    fleet_used = fleet_resources + fleet_reservations
    with connect() as db:
        fleet_registered = db.execute(
            "SELECT COUNT(*) FROM android_instances"
        ).fetchone()[0]
        fleet_runtime_verified = db.execute(
            """SELECT COUNT(*) FROM android_instances i
               JOIN provider_resources p ON p.instance_id=i.id
               WHERE p.simulated=0 AND i.runtime_verified_at IS NOT NULL
                 AND i.status IN ('online','offline')
                 AND lower(p.provider_state) NOT IN ('error','dead','removing')"""
        ).fetchone()[0]
        fleet_runtime_online = db.execute(
            """SELECT COUNT(*) FROM android_instances i
               JOIN provider_resources p ON p.instance_id=i.id
               WHERE p.simulated=0 AND i.status='online'
                 AND i.runtime_seen_at IS NOT NULL
                 AND i.runtime_verified_at IS NOT NULL
                 AND lower(p.provider_state)='running'"""
        ).fetchone()[0]
    with connect() as db:
        active_emulators = db.execute(
            "SELECT COUNT(*) FROM provider_resources WHERE simulated=0 "
            "AND lower(provider_state)='running'"
        ).fetchone()[0]
        reserved_tasks = db.execute(
            "SELECT COUNT(*) FROM rotation_queue WHERE status='reserved'"
        ).fetchone()[0]
    hosts = []
    for name in provider_registry.names():
        provider = provider_registry.get(name)
        limit = provider.capabilities.maximum_instances
        used = persisted.get(name, 0)
        live_count = None
        count_reader = getattr(provider, "_managed_container_count", None)
        if callable(count_reader):
            try:
                live_count = count_reader()
            except ProviderError:
                pass
        if live_count is not None:
            used = live_count
        report = reports.get(name)
        heartbeat_age = None
        heartbeat_status = "missing"
        heartbeat_healthy = not _is_docker_android_provider(name)
        if report is not None:
            try:
                heartbeat_age = int(
                    (now - datetime.fromisoformat(report["reported_at"])).total_seconds()
                )
            except (TypeError, ValueError):
                heartbeat_age = None
            heartbeat_status = (
                report["status"] if heartbeat_age is not None and 0 <= heartbeat_age <= 90
                else "stale"
            )
            heartbeat_healthy = (
                heartbeat_status == "online"
                and bool(report["kvm_available"])
                and bool(report["docker_available"])
            )
        memory_per_instance_mb = int(os.getenv("MONKEY_BOT_ANDROID_MEMORY_MB_PER_INSTANCE", "3072"))
        disk_per_instance_mb = int(os.getenv("MONKEY_BOT_ANDROID_DISK_MB_PER_INSTANCE", "8192"))
        resource_estimate = None
        if (
            _is_docker_android_provider(name)
            and heartbeat_healthy and report is not None
            and report["memory_available_mb"] is not None
            and report["disk_available_mb"] is not None
            and memory_per_instance_mb > 0 and disk_per_instance_mb > 0
            and live_count is not None
        ):
            memory_slots = max(0, int(report["memory_available_mb"]) // memory_per_instance_mb)
            disk_slots = max(0, int(report["disk_available_mb"]) // disk_per_instance_mb)
            provider_slots = max(0, limit - live_count) if limit is not None else 0
            resource_estimate = min(memory_slots, disk_slots, provider_slots, 160)
        hosts.append({
            "provider_name": name,
            "persistent_instances": provider.capabilities.persistent_instances,
            "maximum_instances": limit,
            "persisted_resources": persisted.get(name, 0),
            "live_managed_containers": live_count,
            "used_slots": used,
            "available_slots": (
                max(0, limit - used) if limit is not None else None
            ),
            "heartbeat_status": heartbeat_status,
            "heartbeat_age_seconds": heartbeat_age,
            "heartbeat_healthy": heartbeat_healthy,
            "reported_cpu_count": report["cpu_count"] if report else None,
            "reported_memory_total_mb": report["memory_total_mb"] if report else None,
            "reported_memory_available_mb": report["memory_available_mb"] if report else None,
            "reported_disk_total_mb": report["disk_total_mb"] if report else None,
            "reported_disk_available_mb": report["disk_available_mb"] if report else None,
            "reported_active_containers": report["active_containers"] if report else None,
            "resource_limited_slot_estimate": resource_estimate,
            "memory_mb_per_instance_assumption": memory_per_instance_mb,
            "disk_mb_per_instance_assumption": disk_per_instance_mb,
            "safe_concurrency_estimate": None,
            "capacity_benchmarked": False,
            "eligible_for_auto_placement": (
                provider.capabilities.persistent_instances
                and limit is not None and limit > 0
                and (live_count is not None if callable(count_reader) else True)
                and heartbeat_healthy
            ),
        })
    return {
        "hosts": hosts,
        "fleet_target": 500,
        "fleet_registered": fleet_registered,
        "fleet_registered_slots_remaining": max(0, 500 - fleet_registered),
        "fleet_runtime_verified": fleet_runtime_verified,
        "fleet_rotation_ready": fleet_runtime_verified,
        "fleet_rotation_ready_slots_remaining": max(0, 160 - fleet_runtime_verified),
        "fleet_runtime_online_verified": fleet_runtime_online,
        "fleet_provisioned": fleet_resources,
        "fleet_reservations": fleet_reservations,
        "fleet_allocated": fleet_used,
        "fleet_slots_remaining": max(0, 500 - fleet_used),
        "initial_active_rotation_limit": 160,
        "active_emulators_reported_running": active_emulators,
        "rotation_tasks_reserved": reserved_tasks,
        "safe_active_capacity_verified": False,
        "estimated_resource_limited_slots": min(
            160,
            sum(host["resource_limited_slot_estimate"] or 0 for host in hosts),
        ),
        "capacity_estimate_assumptions": {
            "memory_mb_per_instance": int(os.getenv("MONKEY_BOT_ANDROID_MEMORY_MB_PER_INSTANCE", "3072")),
            "disk_mb_per_instance": int(os.getenv("MONKEY_BOT_ANDROID_DISK_MB_PER_INSTANCE", "8192")),
        },
        "capacity_note": (
            "500 is the saved/provisioned fleet target; 160 is the initial rotation ceiling. "
            "Neither is a measured host capacity. Safe concurrency remains unverified until "
            "real Android sessions are benchmarked on the registered host hardware."
        ),
    }


@router.get("/api/provider-resources")
def list_provider_resources():
    """List actual provider-created emulator resources, separate from profile records."""
    with connect() as db:
        rows = db.execute(
            """SELECT i.id AS instance_id,i.name,p.provider_name,p.external_id,
                      p.provider_state,p.simulated,p.created_at,p.updated_at
               FROM provider_resources p
               JOIN android_instances i ON i.id=p.instance_id
               ORDER BY p.created_at,i.name"""
        ).fetchall()
    return {"resources": [dict(row) for row in rows]}


@router.post("/api/instances/{instance_id}/provision")
def provision_instance(instance_id: str, payload: ProvisionRequest):
    try:
        provider = (
            _select_provider_with_capacity()
            if payload.provider_name.strip().lower() == "auto"
            else provider_registry.get(payload.provider_name)
        )
        return provider_lifecycle.provision(
            instance_id, provider.name, region=payload.region
        )
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.post("/api/instances/provision-batch")
def provision_instances_batch(payload: ProvisionBatchRequest):
    """Provision a small bounded batch; never launch an unbounded emulator farm."""
    if len(set(payload.instance_ids)) != len(payload.instance_ids):
        raise HTTPException(422, "instance_ids must not contain duplicates")

    automatic = payload.provider_name.strip().lower() == "auto"
    provider = None
    if not automatic:
        try:
            provider = provider_registry.get(payload.provider_name)
        except ProviderError as exc:
            _raise_provider_http_error(exc)

        # Check the entire explicit batch before making any external calls.
        limit = provider.capabilities.maximum_instances
        if limit is not None:
            with connect() as db:
                existing_count = db.execute(
                    "SELECT COUNT(*) FROM provider_resources WHERE provider_name=?",
                    (provider.name,),
                ).fetchone()[0]
            if existing_count + len(payload.instance_ids) > limit:
                raise HTTPException(409, "Batch would exceed this provider's maximum instance capacity")

    results = []
    for instance_id in payload.instance_ids:
        try:
            selected = _select_provider_with_capacity() if automatic else provider
            results.append({
                "instance_id": instance_id,
                "ok": True,
                "provider_name": selected.name,
                "instance": provider_lifecycle.provision(
                    instance_id, selected.name, region=payload.region
                ),
            })
        except ProviderError as exc:
            results.append({
                "instance_id": instance_id,
                "ok": False,
                "error": str(exc),
            })
    succeeded = sum(item["ok"] for item in results)
    return {
        "requested": len(payload.instance_ids),
        "succeeded": succeeded,
        "failed": len(results) - succeeded,
        "results": results,
        "batch_limit": 5,
    }


@router.post("/api/instances/{instance_id}/start")
def start_instance(instance_id: str):
    try:
        return provider_lifecycle.start(instance_id)
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.post("/api/instances/{instance_id}/recover")
def recover_android_instance(instance_id: str):
    """Restart a real provider-backed Android container and wait for Android boot."""
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            """SELECT provider_name,external_id,simulated
               FROM provider_resources WHERE instance_id=?""",
            (instance_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "Provider-backed Android instance not found")
        if row["simulated"]:
            raise HTTPException(409, "Simulated instances cannot be recovered as Android devices")
        request = db.execute(
            """SELECT * FROM recovery_requests
               WHERE instance_id=? AND status='approved'
               ORDER BY requested_at DESC LIMIT 1""",
            (instance_id,),
        ).fetchone()
        if not request:
            raise HTTPException(409, "Recovery requires an approved recovery review request")
        if request["attempt_count"] >= 3:
            raise HTTPException(429, "Recovery attempt limit reached; create a new reviewed request")
        db.execute(
            """UPDATE recovery_requests SET attempt_count=attempt_count+1,last_attempt_at=?
               WHERE id=? AND status='approved' AND attempt_count<3""",
            (datetime.now(timezone.utc).isoformat(), request["id"]),
        )
    provider = provider_registry.get(row["provider_name"])
    recover = getattr(provider, "restart", None)
    if not callable(recover):
        raise HTTPException(501, "Configured provider does not support safe Android recovery")
    try:
        status_reader = getattr(provider, "android_status", None)
        if callable(status_reader):
            current = status_reader(row["external_id"])
            if current.get("android_boot_completed") is True:
                with connect() as db:
                    db.execute(
                        "UPDATE recovery_requests SET status='completed',last_error=NULL WHERE id=? AND status='approved'",
                        (request["id"],),
                    )
                return {
                    "instance_id": instance_id,
                    "provider_state": "running",
                    "android_boot_verified": True,
                    "persistent_data_preserved": True,
                    "recovery_performed": False,
                    "message": "Android is already healthy; restart skipped.",
                }
        instance = recover(row["external_id"])
        with connect() as db:
            db.execute(
                "UPDATE recovery_requests SET status='completed',last_error=NULL WHERE id=? AND status='approved'",
                (request["id"],),
            )
        return {
            "instance_id": instance_id,
            "provider_state": instance.state,
            "android_boot_verified": True,
            "persistent_data_preserved": True,
            "recovery_performed": True,
            "message": "Emulator restarted and Android boot was verified.",
        }
    except ProviderError as exc:
        with connect() as db:
            db.execute(
                """UPDATE recovery_requests SET last_error=?
                   WHERE id=? AND status='approved'""",
                (f"Provider recovery failed ({type(exc).__name__}).", request["id"]),
            )
        _raise_provider_http_error(exc)


@router.post("/api/instances/{instance_id}/stop")
def stop_instance(instance_id: str):
    try:
        return provider_lifecycle.stop(instance_id)
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.post("/api/instances/{instance_id}/install-apk")
async def install_android_apk(instance_id: str, apk: UploadFile = File(...)):
    """Install an operator-provided APK; no credentials or game actions are automated."""
    filename = (apk.filename or "").lower()
    if not filename.endswith(".apk"):
        raise HTTPException(400, "Upload must be an .apk file")
    with connect() as db:
        row = db.execute(
            """SELECT provider_name,external_id,simulated
               FROM provider_resources WHERE instance_id=?""",
            (instance_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Provider-backed Android instance not found")
    if row["simulated"]:
        raise HTTPException(409, "Simulated instances do not contain an Android runtime")
    temp_path = None
    total = 0
    try:
        with tempfile.NamedTemporaryFile(prefix="monkey-bot-", suffix=".apk", delete=False) as temp:
            temp_path = temp.name
            while chunk := await apk.read(1024 * 1024):
                total += len(chunk)
                if total > 200 * 1024 * 1024:
                    raise HTTPException(413, "APK exceeds the 200 MiB upload limit")
                temp.write(chunk)
        if total == 0:
            raise HTTPException(400, "APK upload is empty")
        provider = provider_registry.get(row["provider_name"])
        installer = getattr(provider, "install_apk", None)
        if not callable(installer):
            raise HTTPException(501, "Configured provider does not support APK installation")
        return installer(row["external_id"], temp_path)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ProviderError as exc:
        _raise_provider_http_error(exc)
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except FileNotFoundError:
                pass
        await apk.close()


@router.post("/api/instances/{instance_id}/launch-app")
def launch_android_app(instance_id: str, payload: LaunchAppRequest):
    """Launch an installed Android app without handling sign-in credentials."""
    with connect() as db:
        row = db.execute(
            """SELECT provider_name,external_id,simulated
               FROM provider_resources WHERE instance_id=?""",
            (instance_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Provider-backed Android instance not found")
    if row["simulated"]:
        raise HTTPException(409, "Simulated instances do not contain an Android runtime")
    try:
        provider = provider_registry.get(row["provider_name"])
        launcher = getattr(provider, "launch_app", None)
        if not callable(launcher):
            raise HTTPException(501, "Configured provider does not expose Android app launch")
        launcher(row["external_id"], payload.package_name)
        return {"instance_id": instance_id, "package_name": payload.package_name, "launched": True}
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.post("/api/instances/{instance_id}/verify-app")
def verify_android_app_installed(instance_id: str, payload: VerifyAppRequest):
    """Verify Android Package Manager reports the requested package installed."""
    with connect() as db:
        row = db.execute(
            """SELECT provider_name,external_id,simulated
               FROM provider_resources WHERE instance_id=?""",
            (instance_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Provider-backed Android instance not found")
    if row["simulated"]:
        raise HTTPException(409, "Simulated instances do not contain an Android runtime")
    try:
        provider = provider_registry.get(row["provider_name"])
        verifier = getattr(provider, "verify_app_installed", None)
        if not callable(verifier):
            raise HTTPException(501, "Configured provider does not expose Android package verification")
        result = verifier(row["external_id"], payload.package_name)
        return {"instance_id": instance_id, **result}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.get("/api/instances/{instance_id}/android-status")
def get_android_runtime_status(instance_id: str):
    """Report Android framework boot and Play Store package presence."""
    with connect() as db:
        row = db.execute(
            """SELECT provider_name,external_id,simulated
               FROM provider_resources WHERE instance_id=?""",
            (instance_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Provider-backed Android instance not found")
    if row["simulated"]:
        raise HTTPException(409, "Simulated instances do not contain an Android runtime")
    try:
        provider = provider_registry.get(row["provider_name"])
        status_reader = getattr(provider, "android_status", None)
        if not callable(status_reader):
            raise HTTPException(501, "Configured provider does not expose Android runtime diagnostics")
        return status_reader(row["external_id"])
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.get("/api/instances/{instance_id}/provider-status")
def get_provider_instance_status(instance_id: str):
    try:
        return provider_lifecycle.get_status(instance_id)
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.post("/api/instances/provider/reconcile")
def reconcile_provider_instances():
    """Refresh provider lifecycle records without creating or deleting resources."""
    try:
        return provider_lifecycle.reconcile()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _verified_capture_target(instance_id: str):
    """Require a fresh, live Android runtime before reading its screen."""
    from datetime import datetime, timedelta, timezone

    with connect() as db:
        row = db.execute(
            """SELECT p.provider_name,p.external_id,p.simulated,p.provider_state,
                      i.status,i.runtime_seen_at,i.runtime_verified_at
               FROM provider_resources p
               JOIN android_instances i ON i.id=p.instance_id
               WHERE i.id=?""",
            (instance_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Provider-backed Android instance not found")
    if row["simulated"]:
        raise HTTPException(409, "Simulated instances cannot provide live Android screen data")
    if row["provider_state"] != "running" or row["status"] != "online":
        raise HTTPException(409, "Android instance must be running and online")
    if not row["runtime_verified_at"] or not row["runtime_seen_at"]:
        raise HTTPException(409, "Android runtime has not been verified")
    try:
        seen = datetime.fromisoformat(row["runtime_seen_at"])
    except ValueError as exc:
        raise HTTPException(409, "Android runtime heartbeat timestamp is invalid") from exc
    if seen.tzinfo is None or seen < datetime.now(timezone.utc) - timedelta(minutes=5):
        raise HTTPException(409, "Android runtime heartbeat is stale")
    try:
        provider = provider_registry.get(row["provider_name"])
        actual = provider.get_instance(row["external_id"])
        if actual.state.strip().lower() != "running":
            raise HTTPException(409, "Provider confirms the Android environment is not running")
        return provider, row["external_id"]
    except HTTPException:
        raise
    except (ProviderError, ValueError) as exc:
        raise HTTPException(409, f"Unable to verify Android screen target: {exc}") from exc


def _screen_capture(instance_id: str):
    """Capture a real provider-backed Android screen and validate its dimensions."""
    provider, external_id = _verified_capture_target(instance_id)
    try:
        screenshot = getattr(provider, "screenshot", None)
        metrics_reader = getattr(provider, "display_metrics", None)
        if not callable(screenshot) or not callable(metrics_reader):
            raise HTTPException(501, "This provider does not support Android screenshots")
        image = screenshot(external_id)
        metrics = metrics_reader(external_id)
        observation = observe_screenshot(image, expected_metrics=metrics)
        return image, observation
    except HTTPException:
        raise
    except (ProviderError, ScreenObservationError, ValueError) as exc:
        raise HTTPException(409, f"Screen capture failed: {exc}") from exc


def _read_instance_ui_text(instance_id: str):
    """Read non-editable accessibility labels from a real provider-backed instance."""
    provider, external_id = _verified_capture_target(instance_id)
    try:
        reader = getattr(provider, "read_ui_text", None)
        if not callable(reader):
            raise HTTPException(501, "This provider does not support Android UI hierarchy text")
        entries = reader(external_id)
        return {
            "instance_id": instance_id,
            "source": "android_accessibility_hierarchy",
            "text_available": bool(entries),
            "entries": entries,
            "warning": (
                None if entries else
                "No accessibility text was exposed; graphics-rendered game UI may not appear here."
            ),
        }
    except HTTPException:
        raise
    except (ProviderError, ValueError) as exc:
        raise HTTPException(409, f"Android UI text capture failed: {exc}") from exc


@router.get("/api/instances/{instance_id}/ui-text")
def get_instance_ui_text(instance_id: str):
    """Return non-editable Android accessibility text for screen recognition."""
    return _read_instance_ui_text(instance_id)


@router.get("/api/instances/{instance_id}/screenshot")
def get_instance_screenshot(instance_id: str):
    """Return a validated live Android screenshot; requires API authentication."""
    image, observation = _screen_capture(instance_id)
    return Response(
        content=image,
        media_type="image/png",
        headers={
            "X-Screen-Width": str(observation.width),
            "X-Screen-Height": str(observation.height),
            "X-Screen-SHA256": observation.sha256,
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/instances/{instance_id}/screen-observation")
def get_instance_screen_observation(instance_id: str):
    """Return validated dimensions and fingerprint for a live Android capture."""
    _, observation = _screen_capture(instance_id)
    return {
        "width": observation.width,
        "height": observation.height,
        "sha256": observation.sha256,
        "captured_at": observation.captured_at,
    }


@router.get("/api/instance-pool")
def get_instance_pool():
    """Report registered records separately from real, verified Android capacity."""
    with connect() as db:
        rows = db.execute(
            """SELECT i.id,i.status,i.runtime_seen_at,i.runtime_verified_at,
                      p.external_id AS provider_instance_id,
                      p.provider_state,p.simulated AS simulated
               FROM android_instances i
               LEFT JOIN provider_resources p ON p.instance_id=i.id
               ORDER BY i.created_at,i.name"""
        ).fetchall()
    snapshot = PoolSnapshot.from_instances([dict(row) for row in rows])
    return {
        "registered": snapshot.registered,
        "registered_capacity": snapshot.registered_capacity,
        "registered_slots_remaining": snapshot.registered_slots_remaining,
        "provider_backed": snapshot.provider_backed,
        "runtime_verified": snapshot.runtime_verified,
        "rotation_ready": snapshot.rotation_ready,
        "online_now": snapshot.online_now,
        "concurrency_available": max(0, snapshot.maximum_concurrency - snapshot.online_now),
        "rotation_target": snapshot.rotation_target,
        "rotation_slots_remaining": snapshot.rotation_slots_remaining,
        "default_concurrency": snapshot.default_concurrency,
        "maximum_concurrency": snapshot.maximum_concurrency,
        "simulated": snapshot.simulated,
    }


class TapRequest(BaseModel):
    x: int = Field(ge=0, le=10000)
    y: int = Field(ge=0, le=10000)


class KeyInputRequest(BaseModel):
    keycode: int = Field(ge=0, le=300)


class TextInputRequest(BaseModel):
    text: str = Field(min_length=1, max_length=256)


class SwipeRequest(BaseModel):
    x1: int = Field(ge=0, le=10000)
    y1: int = Field(ge=0, le=10000)
    x2: int = Field(ge=0, le=10000)
    y2: int = Field(ge=0, le=10000)
    duration_ms: int = Field(default=400, ge=50, le=60000)


def _verified_control_target(instance_id: str):
    """Resolve a real, running Android target with a fresh runtime heartbeat."""
    from datetime import datetime, timedelta, timezone

    with connect() as db:
        row = db.execute(
            """SELECT p.provider_name,p.external_id,p.simulated,p.provider_state,
                      i.status,i.runtime_seen_at,i.runtime_verified_at
               FROM provider_resources p
               JOIN android_instances i ON i.id=p.instance_id
               WHERE i.id=?""",
            (instance_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "Provider-backed Android instance not found")
    if row["simulated"]:
        raise HTTPException(409, "Simulated instances cannot receive Android input")
    if row["provider_state"] != "running" or row["status"] != "online":
        raise HTTPException(409, "Android instance must be running and online")
    if not row["runtime_verified_at"] or not row["runtime_seen_at"]:
        raise HTTPException(409, "Android runtime has not been verified")
    try:
        seen = datetime.fromisoformat(row["runtime_seen_at"])
    except ValueError as exc:
        raise HTTPException(409, "Android runtime heartbeat timestamp is invalid") from exc
    if seen.tzinfo is None or seen < datetime.now(timezone.utc) - timedelta(minutes=5):
        raise HTTPException(409, "Android runtime heartbeat is stale")
    try:
        provider = provider_registry.get(row["provider_name"])
        # The database heartbeat and cached provider state can briefly lag an
        # external stop. Confirm the live provider state immediately before
        # issuing input; never send taps to a container that is no longer running.
        actual = provider.get_instance(row["external_id"])
        if actual.state.strip().lower() != "running":
            raise HTTPException(409, "Provider confirms the Android environment is not running")
        metrics_reader = getattr(provider, "display_metrics", None)
        if not callable(metrics_reader):
            raise HTTPException(501, "This provider does not support calibrated Android input")
        metrics = metrics_reader(row["external_id"])
        if (
            not isinstance(metrics, dict)
            or not isinstance(metrics.get("width"), int)
            or not isinstance(metrics.get("height"), int)
            or not 1 <= metrics["width"] <= 10000
            or not 1 <= metrics["height"] <= 10000
        ):
            raise HTTPException(409, "Provider returned invalid Android display metrics")
        return provider, row["external_id"], metrics
    except HTTPException:
        raise
    except (ProviderError, ValueError) as exc:
        raise HTTPException(409, f"Unable to verify Android display: {exc}") from exc


@router.post("/api/instances/{instance_id}/input/tap")
def tap_instance_screen(instance_id: str, payload: TapRequest):
    """Send one calibrated tap to a fresh, verified real Android session."""
    provider, external_id, metrics = _verified_control_target(instance_id)
    if payload.x >= metrics["width"] or payload.y >= metrics["height"]:
        raise HTTPException(422, "Tap coordinates are outside the active Android display")
    tap = getattr(provider, "tap", None)
    if not callable(tap):
        raise HTTPException(501, "This provider does not support Android tap input")
    try:
        tap(external_id, payload.x, payload.y)
    except (ProviderError, ValueError) as exc:
        raise HTTPException(409, f"Android tap failed: {exc}") from exc
    return {"instance_id": instance_id, "action": "tap", "x": payload.x, "y": payload.y}


@router.post("/api/instances/{instance_id}/input/key")
def press_instance_key(instance_id: str, payload: KeyInputRequest):
    """Send only common navigation keys to a verified live Android session."""
    allowed_keycodes = {3, 4, 61, 66, 67, 111}
    if payload.keycode not in allowed_keycodes:
        raise HTTPException(422, "Android key is not in the operator allowlist")
    provider, external_id, _ = _verified_control_target(instance_id)
    press_key = getattr(provider, "press_key", None)
    if not callable(press_key):
        raise HTTPException(501, "This provider does not support Android key input")
    try:
        press_key(external_id, payload.keycode)
    except (ProviderError, ValueError) as exc:
        raise HTTPException(409, f"Android key input failed: {exc}") from exc
    return {"instance_id": instance_id, "action": "key", "keycode": payload.keycode}


@router.post("/api/instances/{instance_id}/input/text")
def type_instance_text(instance_id: str, payload: TextInputRequest):
    """Type operator-entered text into a verified live Android session."""
    if any(ord(character) < 32 or ord(character) == 127 for character in payload.text):
        raise HTTPException(422, "Text input cannot contain control characters")
    provider, external_id, _ = _verified_control_target(instance_id)
    type_text = getattr(provider, "type_text", None)
    if not callable(type_text):
        raise HTTPException(501, "This provider does not support Android text input")
    try:
        type_text(external_id, payload.text)
    except (ProviderError, ValueError) as exc:
        raise HTTPException(409, f"Android text input failed: {exc}") from exc
    return {"instance_id": instance_id, "action": "type_text", "characters": len(payload.text)}


@router.post("/api/instances/{instance_id}/input/swipe")
def swipe_instance_screen(instance_id: str, payload: SwipeRequest):
    """Send one calibrated swipe to a fresh, verified real Android session."""
    provider, external_id, metrics = _verified_control_target(instance_id)
    points = ((payload.x1, payload.y1), (payload.x2, payload.y2))
    if any(x >= metrics["width"] or y >= metrics["height"] for x, y in points):
        raise HTTPException(422, "Swipe coordinates are outside the active Android display")
    swipe = getattr(provider, "swipe", None)
    if not callable(swipe):
        raise HTTPException(501, "This provider does not support Android swipe input")
    try:
        swipe(
            external_id, payload.x1, payload.y1, payload.x2, payload.y2,
            payload.duration_ms,
        )
    except (ProviderError, ValueError) as exc:
        raise HTTPException(409, f"Android swipe failed: {exc}") from exc
    return {
        "instance_id": instance_id, "action": "swipe",
        "from": [payload.x1, payload.y1], "to": [payload.x2, payload.y2],
        "duration_ms": payload.duration_ms,
    }


@router.get("/api/instances/{instance_id}/showdown-ocr")
def get_instance_showdown_ocr(instance_id: str):
    """OCR a verified live screenshot and return review-only quest candidates."""
    image, _ = _screen_capture(instance_id)
    try:
        from .showdown_ocr import QuestOCRUnavailable, read_quest_board
        return read_quest_board(image)
    except ImportError as exc:
        raise HTTPException(501, "Install the optional Pillow/pytesseract dependencies and Tesseract executable") from exc
    except Exception as exc:
        from .showdown_ocr import QuestOCRUnavailable
        if isinstance(exc, QuestOCRUnavailable):
            raise HTTPException(501, str(exc)) from exc
        raise

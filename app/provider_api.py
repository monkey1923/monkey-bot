"""Authenticated API routes for provider-backed Android instance lifecycle."""
from __future__ import annotations

import os

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .docker_android_provider import DockerAndroidProvider
from .instance_pool import InstancePoolPolicy, PoolSnapshot
from .database import connect
from .provider_service import ProviderLifecycleService
from .providers import (
    AndroidProvider,
    ProviderError,
    ProviderNotConfigured,
    ProviderRegistry,
)

router = APIRouter()
provider_registry = ProviderRegistry()
provider_lifecycle = ProviderLifecycleService(provider_registry)


def register_provider(provider: AndroidProvider) -> None:
    """Register a real adapter during application startup."""
    provider_registry.register(provider)


def configure_providers_from_environment() -> None:
    """Opt in to the self-hosted Docker adapter explicitly."""
    enabled = os.getenv("MONKEY_BOT_ENABLE_DOCKER_ANDROID", "").strip().lower()
    if enabled in {"1", "true", "yes"} and "docker-android" not in provider_registry.names():
        register_provider(DockerAndroidProvider())


configure_providers_from_environment()


class ProvisionRequest(BaseModel):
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


def _raise_provider_http_error(exc: ProviderError) -> None:
    if isinstance(exc, ProviderNotConfigured):
        raise HTTPException(503, str(exc)) from exc
    raise HTTPException(409, str(exc)) from exc


@router.post("/api/instances/{instance_id}/provision")
def provision_instance(instance_id: str, payload: ProvisionRequest):
    try:
        return provider_lifecycle.provision(
            instance_id, payload.provider_name, region=payload.region
        )
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.post("/api/instances/{instance_id}/start")
def start_instance(instance_id: str):
    try:
        return provider_lifecycle.start(instance_id)
    except ProviderError as exc:
        _raise_provider_http_error(exc)


@router.post("/api/instances/{instance_id}/stop")
def stop_instance(instance_id: str):
    try:
        return provider_lifecycle.stop(instance_id)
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

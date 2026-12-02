"""Persisted lifecycle orchestration for provider-backed Android instances."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .database import connect
from .providers import ProviderError, ProviderRegistry


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ProviderLifecycleService:
    """Coordinates provider calls and records their resource identifiers.

    Starting a cloud environment never marks the Android runtime verified.
    The instance must independently check in through its runtime heartbeat.
    """

    def __init__(self, registry: ProviderRegistry, db_path: str | Path | None = None):
        self.registry = registry
        self.db_path = db_path

    def provision(
        self, instance_id: str, provider_name: str, *, region: str | None = None
    ) -> dict:
        provider = self.registry.get(provider_name)
        # Recover a container whose creation response was lost, but only via
        # a provider-side lookup that verifies stable ownership and storage.
        with connect(self.db_path) as db:
            prior = db.execute(
                "SELECT id,name,status,provider FROM android_instances WHERE id=?",
                (instance_id,),
            ).fetchone()
            prior_resource = db.execute(
                "SELECT instance_id FROM provider_resources WHERE instance_id=?",
                (instance_id,),
            ).fetchone()
        if prior is None:
            raise ProviderError(f"Unknown Monkey Bot instance '{instance_id}'")
        if prior["status"] == "error" and not prior_resource:
            if prior["provider"] != provider.name:
                raise ProviderError(
                    "Unresolved provisioning belongs to a different provider; manual reconciliation required"
                )
            finder = getattr(provider, "find_instance", None)
            if not callable(finder):
                raise ProviderError(
                    "Provider cannot safely discover an uncertain resource; manual reconciliation required"
                )
            try:
                recovered = finder(instance_id)
            except Exception as exc:
                raise ProviderError(
                    "Provider recovery lookup failed; capacity remains reserved for manual reconciliation"
                ) from exc
            if recovered is None:
                raise ProviderError(
                    "No matching provider resource was found; capacity remains reserved for manual reconciliation"
                )
            if recovered.provider != provider.name or recovered.simulated:
                raise ProviderError("Recovered provider resource failed ownership verification")
            timestamp = _now()
            try:
                with connect(self.db_path) as db:
                    db.execute(
                        """INSERT INTO provider_resources
                           (instance_id,provider_name,external_id,provider_state,
                            region,endpoint,simulated,created_at,updated_at)
                           VALUES(?,?,?,?,?,?,?,?,?)""",
                        (
                            instance_id, recovered.provider, recovered.external_id,
                            recovered.state, recovered.region, recovered.endpoint,
                            0, timestamp, timestamp,
                        ),
                    )
                    db.execute(
                        """UPDATE android_instances
                           SET status='offline',provider=?,region=?,endpoint=?,updated_at=?
                           WHERE id=? AND status='error'""",
                        (recovered.provider, recovered.region, recovered.endpoint,
                         timestamp, instance_id),
                    )
            except Exception as exc:
                raise ProviderError(
                    "Recovered resource could not be recorded locally; manual reconciliation required"
                ) from exc
            return self.get_status(instance_id)

        with connect(self.db_path) as db:
            db.execute('BEGIN IMMEDIATE')
            instance = db.execute(
                "SELECT id,name,status FROM android_instances WHERE id=?", (instance_id,)
            ).fetchone()
            if instance is None:
                raise ProviderError(f"Unknown Monkey Bot instance '{instance_id}'")
            if instance["status"] in {"provisioning", "error"}:
                raise ProviderError(
                    "Instance is in an unresolved lifecycle state; reconcile it before provisioning again"
                )
            existing = db.execute(
                "SELECT instance_id FROM provider_resources WHERE instance_id=?",
                (instance_id,),
            ).fetchone()
            if existing:
                raise ProviderError("Instance already has a provider resource")

            # Reserve capacity transactionally before the external provider call.
            # SQLite's BEGIN IMMEDIATE serializes competing reservations so
            # simultaneous requests cannot all claim the same final fleet slots.
            fleet_allocated = db.execute(
                """SELECT
                     (SELECT COUNT(*) FROM provider_resources WHERE simulated=0)
                     +
                     (SELECT COUNT(*) FROM android_instances i
                      WHERE i.status IN ('provisioning','error') AND i.provider IS NOT NULL
                      AND NOT EXISTS (
                        SELECT 1 FROM provider_resources p
                        WHERE p.instance_id=i.id
                      ))"""
            ).fetchone()[0]
            if fleet_allocated >= 500:
                raise ProviderError(
                    "The real emulator fleet limit has been reached (500 persistent instances)"
                )

            provider_limit = provider.capabilities.maximum_instances
            if (
                provider.capabilities.persistent_instances
                and provider_limit is not None
                and provider_limit > 0
            ):
                provider_allocated = db.execute(
                    """SELECT
                         (SELECT COUNT(*) FROM provider_resources
                          WHERE provider_name=? AND simulated=0)
                         +
                         (SELECT COUNT(*) FROM android_instances i
                          WHERE i.status IN ('provisioning','error') AND i.provider=?
                          AND NOT EXISTS (
                            SELECT 1 FROM provider_resources p
                            WHERE p.instance_id=i.id
                          ))""",
                    (provider.name, provider.name),
                ).fetchone()[0]
                if provider_allocated >= provider_limit:
                    raise ProviderError(
                        f"Provider '{provider.name}' has reached its configured capacity "
                        f"({provider_allocated}/{provider_limit})"
                    )

            db.execute(
                "UPDATE android_instances SET status='provisioning',provider=?,region=?,updated_at=? WHERE id=?",
                (provider.name, region, _now(), instance_id),
            )

        try:
            resource = provider.provision(name=instance["name"], region=region, instance_id=instance_id)
        except Exception as exc:
            with connect(self.db_path) as db:
                db.execute(
                    "UPDATE android_instances SET status='error',updated_at=? WHERE id=?",
                    (_now(), instance_id),
                )
            raise ProviderError(f"Provider '{provider.name}' failed to provision the instance") from exc

        timestamp = _now()
        try:
            with connect(self.db_path) as db:
                db.execute(
                    """INSERT INTO provider_resources
                       (instance_id,provider_name,external_id,provider_state,
                        region,endpoint,simulated,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (
                        instance_id, resource.provider, resource.external_id,
                        resource.state, resource.region, resource.endpoint,
                        int(resource.simulated), timestamp, timestamp,
                    ),
                )
                db.execute(
                    """UPDATE android_instances
                       SET status='offline',provider=?,region=?,endpoint=?,updated_at=?
                       WHERE id=?""",
                    (resource.provider, resource.region, resource.endpoint,
                     timestamp, instance_id),
                )
        except Exception as exc:
            # Do not silently hide provider resources if local persistence fails.
            # The provider resource ID is included so it can be reconciled
            # manually rather than provisioned a second time.
            with connect(self.db_path) as db:
                db.execute(
                    "UPDATE android_instances SET status='error',updated_at=? WHERE id=?",
                    (_now(), instance_id),
                )
            raise ProviderError(
                f"Provider created '{resource.external_id}' but its local record "
                "could not be saved; reconcile this resource before retrying"
            ) from exc
        return self.get_status(instance_id)

    def start(self, instance_id: str) -> dict:
        return self._change_state(instance_id, "start")

    def stop(self, instance_id: str) -> dict:
        return self._change_state(instance_id, "stop")

    def get_status(self, instance_id: str) -> dict:
        with connect(self.db_path) as db:
            row = db.execute(
                """SELECT i.id,i.name,i.status,i.runtime_seen_at,i.runtime_verified_at,
                          p.provider_name,p.external_id,p.provider_state,
                          p.region,p.endpoint,p.simulated
                   FROM android_instances i
                   LEFT JOIN provider_resources p ON p.instance_id=i.id
                   WHERE i.id=?""",
                (instance_id,),
            ).fetchone()
        if row is None:
            raise ProviderError(f"Unknown Monkey Bot instance '{instance_id}'")
        return dict(row)

    def reconcile(self, *, runtime_freshness_seconds: int = 300) -> dict:
        """Refresh saved provider states without starting, stopping, or deleting resources."""
        if runtime_freshness_seconds < 30:
            raise ValueError("runtime_freshness_seconds must be at least 30")
        cutoff = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() - runtime_freshness_seconds,
            timezone.utc,
        ).isoformat()
        with connect(self.db_path) as db:
            resources = db.execute(
                """SELECT p.instance_id,p.provider_name,p.external_id,p.provider_state,
                          i.status,i.runtime_seen_at,i.runtime_verified_at
                   FROM provider_resources p
                   JOIN android_instances i ON i.id=p.instance_id
                   ORDER BY p.instance_id"""
            ).fetchall()

        refreshed: list[str] = []
        failures: list[dict[str, str]] = []
        for row in resources:
            try:
                provider = self.registry.get(row["provider_name"])
                actual = provider.get_instance(row["external_id"])
                timestamp = _now()
                state = actual.state.strip().lower()
                with connect(self.db_path) as db:
                    db.execute(
                        """UPDATE provider_resources
                           SET provider_state=?,endpoint=?,updated_at=?
                           WHERE instance_id=?""",
                        (actual.state, actual.endpoint, timestamp, row["instance_id"]),
                    )
                    if state in {"stopped", "terminated"}:
                        db.execute(
                            """UPDATE android_instances
                               SET status='offline',runtime_seen_at=NULL,updated_at=?
                               WHERE id=?""",
                            (timestamp, row["instance_id"]),
                        )
                    elif state in {"error", "dead", "failed"}:
                        db.execute(
                            "UPDATE android_instances SET status='error',updated_at=? WHERE id=?",
                            (timestamp, row["instance_id"]),
                        )
                    elif state in {"running", "starting", "booting"}:
                        verified_fresh = (
                            state == "running"
                            and row["runtime_verified_at"] is not None
                            and row["runtime_seen_at"] is not None
                            and row["runtime_seen_at"] >= cutoff
                        )
                        db.execute(
                            """UPDATE android_instances SET status=?,updated_at=?
                               WHERE id=?""",
                            ("online" if verified_fresh else "offline",
                             timestamp, row["instance_id"]),
                        )
                refreshed.append(row["instance_id"])
            except Exception as exc:
                failures.append({
                    "instance_id": row["instance_id"],
                    "error": f"{type(exc).__name__}: {exc}",
                })
        return {
            "refreshed": refreshed,
            "failed": failures,
            "count": len(refreshed),
            "failure_count": len(failures),
        }

    def _change_state(self, instance_id: str, action: str) -> dict:
        with connect(self.db_path) as db:
            resource = db.execute(
                """SELECT provider_name,external_id
                   FROM provider_resources WHERE instance_id=?""",
                (instance_id,),
            ).fetchone()
        if resource is None:
            raise ProviderError("Instance has no provisioned provider resource")
        provider = self.registry.get(resource["provider_name"])
        try:
            updated = (
                provider.start(resource["external_id"])
                if action == "start"
                else provider.stop(resource["external_id"])
            )
        except Exception as exc:
            with connect(self.db_path) as db:
                db.execute(
                    "UPDATE android_instances SET status='error',updated_at=? WHERE id=?",
                    (_now(), instance_id),
                )
            raise ProviderError(
                f"Provider '{provider.name}' failed to {action} the instance"
            ) from exc
        timestamp = _now()
        with connect(self.db_path) as db:
            db.execute(
                """UPDATE provider_resources
                   SET provider_state=?,endpoint=?,updated_at=?
                   WHERE instance_id=?""",
                (updated.state, updated.endpoint, timestamp, instance_id),
            )
            # A provider saying 'running' is not proof that Android booted or
            # that the game is available. Only the separate runtime heartbeat
            # can move the registry status to online/verified.
            db.execute(
                """UPDATE android_instances
                   SET status='offline',runtime_seen_at=NULL,updated_at=?
                   WHERE id=?""",
                (timestamp, instance_id),
            )
        return self.get_status(instance_id)

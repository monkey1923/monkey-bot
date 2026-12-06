"""One-action-at-a-time handoff from a ready nest task to verified controls.

A task is marked dispatched before input. A verified screen transition marks
it complete; any uncertain result remains dispatched for human inspection.
There is deliberately no automatic retry.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from .inventory_observation import InventoryObservation
from .inventory_task_queue import DispatchCandidate, NestTaskQueue
from .verified_actions import ActionResult, VerifiedAction, VerifiedActionRunner


@dataclass(frozen=True)
class HandoffResult:
    task_id: str
    status: str
    action_result: ActionResult | None
    detail: str


class TaskExecutionHandoff:
    """Validate candidate identity/freshness, then run exactly one verified action."""

    def __init__(
        self,
        queue: NestTaskQueue,
        runner: VerifiedActionRunner,
        max_observation_age_seconds: int = 30,
        clock=lambda: datetime.now(timezone.utc),
    ) -> None:
        if max_observation_age_seconds < 1:
            raise ValueError("max observation age must be positive")
        self.queue = queue
        self.runner = runner
        self.max_observation_age_seconds = max_observation_age_seconds
        self.clock = clock

    def execute_one(
        self,
        candidate: DispatchCandidate,
        observation: InventoryObservation,
        action: VerifiedAction,
    ) -> HandoffResult:
        task = candidate.task
        if not candidate.preflight.ready:
            return HandoffResult(task.task_id, "blocked", None,
                                 "Inventory preflight is not ready.")
        if observation.instance_id != task.instance_id:
            return HandoffResult(task.task_id, "blocked", None,
                                 "Inventory observation belongs to a different nest.")
        if action.action_id != task.task_id:
            return HandoffResult(task.task_id, "blocked", None,
                                 "Action ID must match the queued task ID.")
        try:
            captured = datetime.fromisoformat(observation.captured_at)
            if captured.tzinfo is None:
                raise ValueError("capture timestamp must include timezone")
            age = (self.clock() - captured).total_seconds()
        except (TypeError, ValueError):
            return HandoffResult(task.task_id, "blocked", None,
                                 "Inventory observation timestamp is invalid.")
        if age < -2 or age > self.max_observation_age_seconds:
            return HandoffResult(task.task_id, "blocked", None,
                                 "Inventory observation is stale or from the future.")
        if not self.queue.mark_dispatched(task.task_id):
            return HandoffResult(task.task_id, "not_dispatched", None,
                                 "Task is no longer queued; no input sent.")

        try:
            result = self.runner.run(task.instance_id, action)
        except Exception as exc:
            # Leave task dispatched: input may have been sent before an
            # exception, so an automatic retry could duplicate a purchase/use.
            self.queue.mark_needs_review(task.task_id)
            return HandoffResult(
                task.task_id, "needs_review", None,
                f"Action raised {type(exc).__name__}; task remains dispatched. Inspect before retry.",
            )

        if result.status == "verified":
            completed = self.queue.mark_completed(task.task_id)
            if not completed:
                # The screen changed as expected, but persistence did not.
                # Keep the nest locked until an operator reconciles the record.
                self.queue.mark_needs_review(task.task_id)
            return HandoffResult(
                task.task_id, "completed" if completed else "needs_review",
                result,
                "Verified transition recorded." if completed
                else "Transition verified but queue state changed; inspect manually.",
            )
        self.queue.mark_needs_review(task.task_id)
        return HandoffResult(
            task.task_id, "needs_review", result,
            "No automatic retry. Task remains dispatched for inspection.",
        )

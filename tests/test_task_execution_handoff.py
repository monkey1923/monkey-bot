import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from app.inventory_observation import InventoryObservation
from app.inventory_reader import parse_inventory_ocr
from app.inventory_task_planner import TaskRequirements, TaskPreflight
from app.inventory_task_queue import NestTaskQueue, QueuedNestTask, DispatchCandidate
from app.task_execution_handoff import TaskExecutionHandoff
from app.verified_actions import ActionResult, VerifiedAction


class FakeRunner:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []
    def run(self, instance_id, action):
        self.calls.append((instance_id, action))
        if self.error:
            raise self.error
        return self.result


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = NestTaskQueue(Path(self.tmp.name) / "tasks.sqlite")
        req = TaskRequirements("task-1", {"food": 1000})
        self.queue.enqueue("task-1", "nest-1", "build", 10, req)
        self.task = QueuedNestTask("task-1", "nest-1", "build", 10, req, 1.0)
        self.candidate = DispatchCandidate(
            self.task, TaskPreflight("task-1", True, (("Food x1,000", 1),), (), ()),
        )
        self.observation = InventoryObservation(
            "nest-1", datetime.now(timezone.utc).isoformat(),
            "bag.resource_speed", parse_inventory_ocr("Food x1,000 5"),
        )
        self.action = VerifiedAction(
            "task-1", "nest.home", "nest.home", "tap", x=10, y=20,
        )
    def tearDown(self):
        self.tmp.cleanup()
    def handoff(self, runner):
        return TaskExecutionHandoff(self.queue, runner)

    def test_verified_single_action_marks_task_completed(self):
        runner = FakeRunner(ActionResult("task-1", "verified", "nest.home",
                                         "nest.home", "ok"))
        result = self.handoff(runner).execute_one(
            self.candidate, self.observation, self.action,
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(self.queue.snapshot()["completed"], 1)


    def test_verified_action_with_failed_queue_completion_is_flagged_for_review(self):
        runner = FakeRunner(ActionResult("task-1", "verified", "nest.home",
                                         "nest.home", "ok"))
        original = self.queue.mark_completed
        self.queue.mark_completed = lambda task_id: False
        try:
            result = self.handoff(runner).execute_one(
                self.candidate, self.observation, self.action,
            )
        finally:
            self.queue.mark_completed = original
        self.assertEqual(result.status, "needs_review")
        row = self.queue.list_tasks()[0]
        self.assertEqual(row["state"], "dispatched")
        self.assertEqual(row["status"], "needs_review")
        self.assertEqual(self.queue.snapshot()["needs_review"], 1)

    def test_postcondition_failure_stays_dispatched_without_retry(self):
        runner = FakeRunner(ActionResult("task-1", "postcondition_failed",
                                         "nest.home", "unknown", "inspect"))
        result = self.handoff(runner).execute_one(
            self.candidate, self.observation, self.action,
        )
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(self.queue.snapshot()["dispatched"], 1)
        self.assertEqual(self.queue.list_tasks()[0]["status"], "needs_review")

    def test_stale_observation_sends_no_input(self):
        old = InventoryObservation(
            "nest-1", "2020-01-01T00:00:00+00:00", "bag.resource_speed",
            self.observation.snapshot,
        )
        runner = FakeRunner()
        result = self.handoff(runner).execute_one(self.candidate, old, self.action)
        self.assertEqual(result.status, "blocked")
        self.assertEqual(runner.calls, [])

    def test_wrong_nest_or_action_id_sends_no_input(self):
        runner = FakeRunner()
        wrong_nest = InventoryObservation(
            "nest-2", self.observation.captured_at, "bag.resource_speed",
            self.observation.snapshot,
        )
        self.assertEqual(
            self.handoff(runner).execute_one(
                self.candidate, wrong_nest, self.action).status, "blocked",
        )
        wrong_action = VerifiedAction(
            "different", "nest.home", "nest.home", "tap", x=1, y=1,
        )
        self.assertEqual(
            self.handoff(runner).execute_one(
                self.candidate, self.observation, wrong_action).status, "blocked",
        )
        self.assertEqual(runner.calls, [])

    def test_runner_exception_does_not_requeue_or_retry(self):
        runner = FakeRunner(error=RuntimeError("uncertain input state"))
        result = self.handoff(runner).execute_one(
            self.candidate, self.observation, self.action,
        )
        self.assertEqual(result.status, "needs_review")
        self.assertEqual(self.queue.snapshot()["dispatched"], 1)
        self.assertEqual(self.queue.list_tasks()[0]["status"], "needs_review")
        self.assertEqual(len(runner.calls), 1)

    def test_unready_candidate_is_blocked(self):
        runner = FakeRunner()
        blocked = DispatchCandidate(
            self.task, TaskPreflight("task-1", False, (), (), ("missing supplies",)),
        )
        result = self.handoff(runner).execute_one(
            blocked, self.observation, self.action,
        )
        self.assertEqual(result.status, "blocked")
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()

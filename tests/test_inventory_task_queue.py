import tempfile
import unittest
from pathlib import Path

from app.inventory_observation import InventoryObservation
from app.inventory_reader import parse_inventory_ocr
from app.inventory_task_queue import NestTaskQueue
from app.inventory_task_planner import TaskRequirements


def inventory(instance_id, text):
    return InventoryObservation(
        instance_id=instance_id, captured_at="2026-12-06T12:00:00+00:00",
        screen_id="bag.resource_speed", snapshot=parse_inventory_ocr(text),
    )


class NestTaskQueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = NestTaskQueue(Path(self.tmp.name) / "tasks.sqlite")
    def tearDown(self):
        self.tmp.cleanup()

    def add(self, task_id, nest, priority, deficit=1000):
        self.queue.enqueue(
            task_id, nest, "build", priority,
            TaskRequirements(task_id, {"food": deficit}),
        )

    def test_candidates_are_priority_ordered_and_require_matching_nest_inventory(self):
        self.add("low", "nest-a", 1)
        self.add("high", "nest-b", 10)
        self.add("wrong-nest", "nest-c", 20)
        candidates = self.queue.candidates({
            "nest-a": inventory("nest-a", "Food x1,000 3"),
            "nest-b": inventory("nest-b", "Food x1,000 2"),
        })
        self.assertEqual([c.task.task_id for c in candidates], ["high", "low"])


    def test_candidate_batch_contains_at_most_one_ready_task_per_nest(self):
        self.add("nest-a-high", "nest-a", 20)
        self.add("nest-a-low", "nest-a", 10)
        self.add("nest-b", "nest-b", 15)
        observations = {
            "nest-a": inventory("nest-a", "Food x1,000 5"),
            "nest-b": inventory("nest-b", "Food x1,000 5"),
        }
        candidates = self.queue.candidates(observations, limit=10)
        self.assertEqual(
            [(c.task.task_id, c.task.instance_id) for c in candidates],
            [("nest-a-high", "nest-a"), ("nest-b", "nest-b")],
        )

    def test_candidates_skip_nests_with_active_or_review_tasks(self):
        self.add("active", "nest-a", 20)
        self.add("waiting", "nest-a", 10)
        self.add("other", "nest-b", 5)
        self.assertTrue(self.queue.mark_dispatched("active"))
        self.assertTrue(self.queue.mark_needs_review("active"))
        candidates = self.queue.candidates({
            "nest-a": inventory("nest-a", "Food x1,000 5"),
            "nest-b": inventory("nest-b", "Food x1,000 5"),
        })
        self.assertEqual([c.task.task_id for c in candidates], ["other"])

    def test_insufficient_or_uncertain_inventory_never_dispatches(self):
        self.add("short", "nest-a", 10, 2000)
        self.add("uncertain", "nest-b", 9, 1000)
        candidates = self.queue.candidates({
            "nest-a": inventory("nest-a", "Food x1,000 1"),
            "nest-b": inventory("nest-b", "Food x1,000 2\nUnknown Token x1 3"),
        })
        self.assertEqual(candidates, ())
        self.assertEqual(self.queue.snapshot()["queued"], 2)

    def test_dispatch_and_completion_transitions_are_guarded(self):
        self.add("task", "nest-a", 5)
        self.assertFalse(self.queue.mark_completed("task"))
        self.assertTrue(self.queue.mark_dispatched("task"))
        self.assertFalse(self.queue.mark_dispatched("task"))
        self.assertTrue(self.queue.mark_completed("task"))
        self.assertEqual(self.queue.snapshot()["completed"], 1)


    def test_only_one_task_per_nest_can_be_dispatched_at_once(self):
        self.add("task-a", "nest-a", 10)
        self.add("task-b", "nest-a", 9)
        self.add("other-nest", "nest-b", 8)
        # Competing workers may both have read candidates, but the atomic
        # state transition admits only one task for a given nest.
        self.assertTrue(self.queue.mark_dispatched("task-a"))
        self.assertFalse(self.queue.mark_dispatched("task-b"))
        self.assertTrue(self.queue.mark_dispatched("other-nest"))
        self.assertEqual(self.queue.snapshot()["dispatched"], 2)
        self.assertTrue(self.queue.mark_completed("task-a"))
        self.assertTrue(self.queue.mark_dispatched("task-b"))


    def test_manual_review_requires_explicit_resolution_before_nest_unlocks(self):
        self.add("uncertain-a", "nest-a", 10)
        self.add("waiting-a", "nest-a", 9)
        self.assertTrue(self.queue.mark_dispatched("uncertain-a"))
        self.assertTrue(self.queue.mark_needs_review("uncertain-a"))
        self.assertFalse(self.queue.mark_dispatched("waiting-a"))
        with self.assertRaises(ValueError):
            self.queue.resolve_for_review("uncertain-a", "retry", "try again")
        with self.assertRaises(ValueError):
            self.queue.resolve_for_review("uncertain-a", "confirmed_not_executed", "no")
        self.assertFalse(self.queue.mark_dispatched("waiting-a"))
        self.assertTrue(self.queue.resolve_for_review(
            "uncertain-a", "verified_complete", "Manually checked game state"
        ))
        self.assertFalse(self.queue.resolve_for_review(
            "uncertain-a", "verified_complete", "Already resolved manually"
        ))
        self.assertTrue(self.queue.mark_dispatched("waiting-a"))
        self.assertEqual(self.queue.snapshot()["completed"], 1)

    def test_confirmed_not_executed_resolution_cancels_task(self):
        self.add("uncertain", "nest-a", 10)
        self.assertTrue(self.queue.mark_dispatched("uncertain"))
        self.assertTrue(self.queue.mark_needs_review("uncertain"))
        self.assertTrue(self.queue.resolve_for_review(
            "uncertain", "confirmed_not_executed",
            "Confirmed no action reached the game",
        ))
        self.assertEqual(self.queue.snapshot()["cancelled"], 1)


    def test_list_tasks_exposes_bounded_status_without_requirements_or_secrets(self):
        self.add("queued-task", "nest-a", 2)
        self.add("active-task", "nest-b", 10)
        self.assertTrue(self.queue.mark_dispatched("active-task"))
        rows = self.queue.list_tasks()
        self.assertEqual([row["task_id"] for row in rows],
                         ["active-task", "queued-task"])
        self.assertEqual(rows[0]["state"], "dispatched")
        self.assertEqual(rows[0]["status"], "dispatched")
        self.assertNotIn("resource_deficits", rows[0])
        self.assertEqual(len(self.queue.list_tasks(state="queued")), 1)
        with self.assertRaises(ValueError):
            self.queue.list_tasks(state="unknown")
        with self.assertRaises(ValueError):
            self.queue.list_tasks(limit=501)

    def test_dispatched_task_must_be_flagged_before_manual_resolution(self):
        self.add("active", "nest-a", 10)
        self.assertTrue(self.queue.mark_dispatched("active"))
        self.assertFalse(self.queue.resolve_for_review("active", "confirmed_not_executed", "Confirmed no action took effect"))
        self.assertTrue(self.queue.mark_needs_review("active"))
        self.assertTrue(self.queue.resolve_for_review("active", "confirmed_not_executed", "Confirmed no action took effect"))

    def test_active_dispatched_task_is_not_review_until_flagged(self):
        self.add("active", "nest-a", 10)
        self.assertTrue(self.queue.mark_dispatched("active"))
        self.assertFalse(self.queue.resolve_for_review("active", "confirmed_not_executed", "Confirmed no action took effect"))
        self.assertTrue(self.queue.mark_needs_review("active"))
        self.assertEqual(self.queue.snapshot()["active_dispatched"], 0)
        self.assertEqual(self.queue.snapshot()["needs_review"], 1)


    def test_needs_review_filter_returns_only_flagged_dispatched_tasks(self):
        self.add("active", "nest-a", 10)
        self.add("review", "nest-b", 9)
        self.assertTrue(self.queue.mark_dispatched("active"))
        self.assertTrue(self.queue.mark_dispatched("review"))
        self.assertTrue(self.queue.mark_needs_review("review"))
        rows = self.queue.list_tasks(state="needs_review")
        self.assertEqual([row["task_id"] for row in rows], ["review"])
        self.assertEqual(rows[0]["state"], "dispatched")
        self.assertEqual(rows[0]["status"], "needs_review")
        self.assertEqual(len(self.queue.list_tasks(state="dispatched")), 2)

    def test_cancel_only_queued_or_blocked_task(self):
        self.add("task", "nest-a", 5)
        self.assertTrue(self.queue.cancel("task"))
        self.assertFalse(self.queue.cancel("task"))
        self.assertEqual(self.queue.snapshot()["cancelled"], 1)

    def test_duplicate_task_id_rejected(self):
        self.add("same", "nest-a", 5)
        with self.assertRaises(Exception):
            self.add("same", "nest-b", 3)


if __name__ == "__main__":
    unittest.main()

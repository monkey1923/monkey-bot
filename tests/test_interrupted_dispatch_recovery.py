from app.inventory_task_queue import NestTaskQueue
from app.inventory_task_planner import TaskRequirements


def test_recovery_preserves_queue_and_blocks_duplicate_dispatch(tmp_path):
    path = tmp_path / "tasks.sqlite3"
    queue = NestTaskQueue(path)
    for task, nest in [("interrupted", "a"), ("waiting", "a"), ("finished", "b")]:
        queue.enqueue(task, nest, "training", 1, TaskRequirements(
            task_id=task, resource_deficits={}, enabled_item_labels=()))
    assert queue.mark_dispatched("interrupted")
    assert queue.mark_dispatched("finished")
    assert queue.mark_completed("finished")
    queue = NestTaskQueue(path)
    assert queue.recover_interrupted_dispatches() == 1
    assert queue.recover_interrupted_dispatches() == 0
    assert queue.snapshot()["completed"] == 1
    assert queue.snapshot()["queued"] == 1
    assert queue.snapshot()["needs_review"] == 1
    assert not queue.mark_dispatched("waiting")
    assert queue.resolve_for_review("interrupted", "confirmed_not_executed",
                                    "Verified no action was applied")
    assert queue.mark_dispatched("waiting")

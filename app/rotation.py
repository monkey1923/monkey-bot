"""Planning helpers for bounded Android instance rotation.

This module plans batches only. It does not start Android environments or
interact with any game; a future worker must enforce these limits at runtime.
"""

from __future__ import annotations

from collections.abc import Iterable

MAX_SAVED_INSTANCES = 500
MAX_CONCURRENT_INSTANCES = 10
MAX_SESSION_MINUTES = 15


def plan_rotation_batches(
    instance_ids: Iterable[str],
    *,
    max_concurrent: int = MAX_CONCURRENT_INSTANCES,
    session_minutes: int = MAX_SESSION_MINUTES,
) -> list[dict[str, object]]:
    """Split saved instance IDs into ordered batches of at most 10.

    Each batch is assigned a maximum run window of at most 15 minutes.
    The caller is responsible for stopping a batch before starting the next.
    """
    ids = list(instance_ids)
    if len(ids) > MAX_SAVED_INSTANCES:
        raise ValueError(f"at most {MAX_SAVED_INSTANCES} saved instances are supported")
    if len(ids) != len(set(ids)):
        raise ValueError("instance IDs must be unique")
    if not 1 <= max_concurrent <= MAX_CONCURRENT_INSTANCES:
        raise ValueError(
            f"max_concurrent must be between 1 and {MAX_CONCURRENT_INSTANCES}"
        )
    if not 1 <= session_minutes <= MAX_SESSION_MINUTES:
        raise ValueError(
            f"session_minutes must be between 1 and {MAX_SESSION_MINUTES}"
        )

    batches: list[dict[str, object]] = []
    duration_seconds = session_minutes * 60
    for index, start in enumerate(range(0, len(ids), max_concurrent), start=1):
        batches.append(
            {
                "batch_number": index,
                "instance_ids": ids[start : start + max_concurrent],
                "duration_seconds": duration_seconds,
            }
        )
    return batches

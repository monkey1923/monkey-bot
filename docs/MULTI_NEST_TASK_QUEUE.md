# Multi-Nest Inventory-Gated Task Queue

`NestTaskQueue` stores desired tasks per nest and exposes priority-ordered
dispatch candidates only when the caller supplies a verified inventory
observation for that exact nest and the inventory task preflight succeeds.

## Guarantees

- Higher integer priority sorts first; ties use creation time then task ID.
- An observation for a different nest is never substituted.
- Missing observations, insufficient resource packs, OCR warnings, and
  protected/unknown item requests prevent a task from appearing as a candidate.
- Candidate evaluation is read-only and leaves tasks queued.
- Each candidate batch includes at most one ready task per nest, in priority order; nests with an active or review-held task are skipped so other nests can use the available dispatch capacity.
- Dispatch and completion transitions are explicit and state-guarded.
- The atomic dispatch transition allows at most one in-flight task per nest; separate nests can still dispatch concurrently. A task left dispatched for manual review continues to hold that nest until resolved.
- The operator API and dashboard distinguish active dispatched work from `needs_review`; the dedicated filter returns only dispatched tasks explicitly flagged for review.
- `list_tasks()` provides a bounded operator view of task state, nest, type, priority, timestamps, and any manual-resolution note without exposing inventory requirement payloads.
- The queue does not execute game actions or spend items.

The caller must refresh inventory immediately before dispatch and must separately
verify the game screen/task state. Candidate batches avoid allowing one nest's
backlog to crowd out other eligible nests. This queue still does not provide
automatic retry or event-specific Showdown policy.


## Resolving a dispatched task that needs review

A dispatched task deliberately holds its nest after an uncertain action. It is
not automatically retried or expired. An operator can explicitly resolve it
only after checking the game: use `verified_complete` when the result is
independently verified, or `confirmed_not_executed` only when it is confirmed
that no action took effect. A non-empty explanatory operator note is required
and stored with the task. This releases the nest for later queued work; it does
not send game input.

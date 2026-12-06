# Inventory Task Preflight

`plan_task_preflight` evaluates a task against one verified Bag observation.
It is deliberately a planning-only layer.

- Resource deficits must be non-negative integers.
- Resource packs are selected from observed counts, largest denomination
  first, and only when the entire deficit can be covered.
- Any OCR or unknown-item warning blocks the complete preflight.
- Choice boxes and review-only items remain ineligible.
- Speedups/buffs are considered only when the task explicitly lists them as
  enabled requirements.
- A blocked task returns no spend plan, even if part of its deficit could be
  covered.

This module does not check whether a game task is currently active, calculate
its true in-game resource cost, execute taps, or guarantee the observation is
still fresh. The caller must obtain a new verified observation immediately
before any future action layer and independently verify task state. No item is
used by this module.

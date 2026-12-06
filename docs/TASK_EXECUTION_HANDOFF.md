# Task Execution Handoff

`TaskExecutionHandoff` is the narrow boundary between inventory-gated queue
candidates and the existing single-step `VerifiedActionRunner`.

Before input it checks:
- candidate preflight is ready;
- inventory observation belongs to the same nest;
- action ID matches the queued task ID;
- capture timestamp is timezone-aware and no older than the configured limit;
- queue task is still queued.

It marks the task dispatched before sending one action. The existing runner
then verifies the expected screen before and after input. Only a verified
transition marks the task complete.

Any failed precondition, failed postcondition, or exception leaves the task
uncompleted and does not trigger a retry. It remains dispatched for inspection,
because input may already have reached the game. This module does not create
game-specific tap coordinates or infer task completion from inventory alone.

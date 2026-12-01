# Bounded instance rotation

## Agreed operating policy

- Keep up to **500 saved instance records** in the registry.
- Run no more than **10 Android instances at the same time**.
- Give each batch a maximum **15-minute operating window**.
- Stop the current batch before starting the next batch.
- Preserve the saved account/instance records between batches; a rotation is
  not a deletion or a reset of the saved account inventory.

For example, 23 queued instances are planned as batches of 10, 10, and 3.
Each batch receives a 900-second window. A full 500-instance queue would be
50 batches, or 12 hours 30 minutes of scheduled windows, excluding startup,
shutdown, cooldown, and recovery time.

## Implementation boundary

`app/rotation.py` currently provides deterministic batch planning and enforces
the policy limits. It does **not** launch, stop, or restore Android instances.
A future runtime worker must:
1. acquire no more than 10 instance slots;
2. start one batch and record its start time;
3. stop all instances in that batch no later than 900 seconds after start;
4. verify shutdown before launching the next batch;
5. record failures and leave unstarted instances queued;
6. recover safely after a worker or host restart.

Do not treat a host heartbeat as proof that Android or the game is running.
Do not store passwords, recovery codes, verification codes, or other secrets
in account records. Any future remote control must use authenticated,
encrypted connections and comply with applicable game and platform rules.

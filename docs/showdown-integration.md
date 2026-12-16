# Showdown integration handoff

This branch adds decision logic, persistence, reward selection and worker interfaces. It does not replace the existing runtime or dashboard.

## Integration checklist
- Implement the concrete adapter required by app/showdown_worker.py, showdown_execution.py and showdown_reward_execution.py using existing verified screen navigation.
- Supply fresh identity, event phase, personal points, attempts, active quest and explicit active_slot_verified evidence. Never infer an empty slot from missing OCR.
- Supply verified quest feasibility from live inventory, not screenshot examples. Register routine capabilities only after validation.
- Keep existing premium-spending guards. Owned-egg hatching needs a dedicated safe path.
- Use a shared SQLite database for ShowdownStore and QuestReservations across workers. Serialize actions per nest and reconcile uncertain reservations before retrying.
- Wire independent quest and reward toggles and adjustable target (default 2400) using showdown_settings.py.
- Schedule unfinished nests fairly within existing 15-minute visits; schedule reward collection separately after event end, including nests already at target.
- Enforce adapter timeouts and recheck settings, identity and event phase before mutations.
- Display persisted progress as observations, not live readings.

## Validation
Run `python -m pytest tests -k showdown` from the repository root. This includes the six standalone Showdown test modules (55 prepared cases). Results have not yet been verified.
Add adapter and integration tests before enabling live actions. Verify one nest first, then multiple nests sharing an alliance board, then separate alliances. Test restart, uncertain acceptance, uncertain submission, shuffled reward positions and event rollover.

No live gameplay validation has been completed on this branch. Do not enable by default. Existing main runtime and dashboard remain the integration owner's responsibility.

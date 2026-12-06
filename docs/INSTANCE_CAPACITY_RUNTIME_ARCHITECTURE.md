# Instance Capacity and Runtime Architecture

## Product targets

- Registry capacity: 500 instance profiles.
- Initial active operating ceiling: 160 instances.
- The 500-profile capacity is a management/queue target, not a promise that one Chromebook can execute 500 Android guests simultaneously.
- Runtime execution must be separated from the control plane so workloads can be placed on a Chromebook, Android devices, or remote hosts.
- iPhone support is a management-client target. iOS does not permit a third-party app to host arbitrary Android emulator guests.

## Architecture

### Control plane
Owns durable instance records, desired state, scheduling, leases, health reports, and audit events. It must remain responsive when a runtime host disconnects.

### Runtime agents
Each host runs an agent that registers its host identity and capabilities, polls or receives assigned work, starts/stops supported guests, and reports heartbeats. A host advertises measured capacity rather than accepting an unsafe fixed number of guests.

### Instance lifecycle
Use explicit states: created, queued, starting, running, stopping, stopped, unhealthy, and error. State transitions are performed by the control plane and recorded with timestamps and reasons.

### Scheduling and safety
- Enforce a configurable global active limit (initially 160).
- Enforce per-host CPU, memory, storage, and platform limits.
- Use expiring leases so a disconnected agent cannot retain assignments forever.
- Require heartbeat freshness before an instance is counted as healthy.
- Apply bounded retries with backoff; never create duplicate guests after an uncertain start.
- Keep credentials and game account secrets out of logs and ordinary instance metadata.

## Platform boundaries

- Chromebook/Linux: candidate host for Linux-based orchestration and Android virtualization only when the device exposes the required virtualization support and has sufficient measured resources.
- Android phones: supported as managed endpoints or runtime hosts only through an explicitly installed, permitted runtime agent; capacity is device-dependent.
- iPhone: dashboard/control client and notifications. Do not represent iOS as an Android-emulator host.
- Remote Linux hosts: preferred path for scaling beyond the Chromebook's measured capacity.

## Delivery sequence

1. Make the instance registry and lifecycle state machine durable and testable.
2. Add host registration, capability reporting, heartbeats, and expiring leases.
3. Add a scheduler enforcing global and per-host limits.
4. Add one real runtime adapter and integration tests before claiming guest execution works.
5. Add additional platform adapters only after validating each platform's actual capabilities.
6. Run load tests with 500 registered profiles and separately test the initial 160-active scheduling ceiling.

## Acceptance criteria

- 500 profiles can be stored, queried, and queued without requiring 500 running guests.
- The scheduler never assigns more than the configured global active limit.
- A host cannot be assigned beyond its advertised resource budget.
- Stale host leases expire and assignments become recoverable.
- Dashboard status distinguishes registered, queued, starting, running, and unhealthy instances.
- Runtime support is reported per platform based on a successful adapter check, not inferred from a device label.

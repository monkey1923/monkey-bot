# Monkey Bot control-plane architecture

This document records the implementation boundary between the current control plane and the future Android fleet. It is intentionally conservative: a database record is not a provisioned emulator, a heartbeat is not proof that Ant Legion is open, and a recommendation is not an in-game action.

## Current implemented foundation

- FastAPI control plane with bearer-token protection for data APIs.
- SQLite persistence with additive migrations.
- Account and Android-instance registries.
- Historical account-to-instance assignments, with database-enforced one-active-assignment-per-account and one-active-assignment-per-instance.
- Provider resource and host heartbeat records.
- A bounded rotation queue/worker foundation and operator-review screen observations.
- Account activity records for stamina, rallies, event points, upgrades, and notes.
- A seven-day Showdown tracker. R4s retain control of the game board; quest recommendations are informational and do not reserve, claim, clear, or collect offers.
- Responsive browser/PWA dashboard for Chromebook, iPhone, and Android browsers.

## Capacity contract

The management target is 500 persistent instance records/resources, with an initial operating limit of 160 active rotation slots. These are separate limits:

1. **Registered**: an account or instance exists in the control-plane database.
2. **Provisioned**: a provider resource and persistent storage have been created.
3. **Booted**: Android framework readiness has been observed.
4. **Runtime-reported**: the Android-side heartbeat client has checked in.
5. **Game-ready**: an operator has manually verified the intended game and account state.

Only measured, provider-backed capacity may be advertised as available. The 4-vCPU/4-GB/80-GB ZMTO application is not assumed provisioned until provider support confirms the VPS is linked and the host passes preflight. One small VPS is a control-plane candidate, not a credible 160-emulator host.

## Target service boundaries

```text
Browser/PWA (Chromebook, iPhone, Android)
                 |
          HTTPS / API token
                 |
        FastAPI control plane
          |       |       |
       SQLite  Scheduler  Notification outbox
          |       |       |
   Account/instance  bounded workers -> email/push adapter (future)
   assignments
          |
     Provider adapter
          |
   Linux Android hosts (Docker + KVM)
          |
   persistent Android containers/volumes
```

The control plane owns identities, assignments, schedules, audit records, and desired state. Host agents report measured health and execute only explicitly approved infrastructure lifecycle operations. Android runtime clients report Android-level health separately from host health.

## Data model invariants

- An account can have at most one active instance assignment.
- An instance can have at most one active account assignment.
- Releasing an assignment preserves its history; reassignment creates a new row.
- Account identifiers are operator-defined references, not passwords.
- Instance IDs are stable control-plane identifiers; provider resource IDs remain provider-scoped.
- Heartbeats are timestamped observations and become stale; they do not silently change a resource into a verified game-ready state.
- Scheduled work must be bounded, idempotent, auditable, and subject to the active-concurrency ceiling.
- Notifications are derived from state changes and should be delivered through a retryable outbox, not sent inside a database transaction.

## Secrets and network isolation

- Never store game passwords, Google passwords, API bearer tokens, or VPN credentials in ordinary account/instance columns, logs, screenshots, activity details, or source control.
- Runtime configuration belongs in environment variables or a deployment secret manager.
- Future per-instance VPN profiles must use encrypted-at-rest secret material, with the encryption key supplied separately at runtime. Store only a secret reference and non-sensitive connection metadata in the ordinary instance record.
- Never return secret material from dashboard/API read endpoints. Redact it from exceptions and logs.
- VPN routing must be explicitly assigned and health-checked per instance; a provider/host heartbeat does not prove that an instance's traffic is using the intended tunnel.
- Remote control endpoints must use HTTPS or a private authenticated tunnel. Do not expose Docker sockets or ADB ports directly to the public internet.

## Incremental implementation sequence

1. Keep the registry, assignment constraints, migrations, and API authentication covered by tests.
2. Add an auditable schedule model and a bounded scheduler that only enqueues approved task types; do not add unattended gameplay actions.
3. Add a notification outbox with retry/backoff and a provider-neutral delivery interface.
4. Add a secret-reference abstraction and encrypted per-instance VPN profile storage. Do not implement plaintext fallback.
5. Confirm the ZMTO VPS is actually provisioned, then deploy the control plane with backups, HTTPS/private access, and host monitoring.
6. Connect one Linux Android host and benchmark one persistent emulator end-to-end.
7. Scale only after measured resource and stability tests. Preserve the 160 active-slot ceiling until a host fleet demonstrates safe capacity; 500 is a management target, not a runtime promise.

## Operational gates

Before enabling a worker: require explicit configuration, a healthy database, a bounded concurrency setting, a stop/shutdown path, and observable task outcomes. Before adding hosts: require fresh host heartbeats, KVM/Docker checks, disk and memory headroom, and provider allocation accounting. Before enabling any game-facing handler: require operator-defined evidence, conservative confidence thresholds, manual review for ambiguous states, and compliance with game rules and platform protections.

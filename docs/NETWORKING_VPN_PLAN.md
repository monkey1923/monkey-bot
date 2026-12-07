# Runtime networking and VPN plan

Per-instance VPN routing is a planned capability. It is not active in the current runtime, and the host agent must not claim a guest is VPN-protected until the tunnel and routing checks pass.

## Intended rollout

1. **Stabilize guest lifecycle first.** Provision, start, identify, stop, and recover Android guests reliably. A network tunnel must not be layered onto an unreliable guest lifecycle.
2. **Add a provider-neutral tunnel manager.** Start with WireGuard-compatible profiles supplied by the operator. Keep private keys out of the database, logs, dashboard responses, and source control. Load secrets from protected host-side files or a secret store.
3. **Isolate routing per guest.** Each guest assigned a VPN profile must have its own network namespace or equivalent isolated routing boundary. Do not silently route unrelated host traffic through a guest tunnel.
4. **Enforce a fail-closed kill switch.** If the tunnel is down, DNS fails, or the observed egress does not match the configured tunnel, block guest network access rather than falling back to the host's public route.
5. **Expose truthful health state.** Dashboard states should distinguish unconfigured, connecting, protected, degraded, and blocked. A successful VPN process launch alone is not proof of protected traffic.
6. **Load-test before fleet rollout.** Measure CPU, memory, bandwidth, tunnel count, provider concurrency limits, and recovery behavior at small scale before increasing active guests.

## Safety and operating boundaries

- VPNs are for privacy and securing network traffic, not bypassing game rules, bans, access controls, rate limits, or regional restrictions.
- Do not rotate addresses automatically to evade service enforcement.
- Respect the VPN provider's device, connection, and bandwidth limits.
- Keep the coordinator's management connection separate from guest egress routing so a guest tunnel failure cannot strand host management.
- Do not store provider passwords or private keys in SQLite, GitHub, browser storage, or application logs.

## Current status

No VPN provider is selected and no tunnel manager is implemented. The first implementation target is a single WireGuard profile on one test guest, with a verified kill switch and egress check. Multi-profile and fleet scaling comes only after that test passes.

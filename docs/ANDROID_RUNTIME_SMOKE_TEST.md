# Android runtime smoke-test gate

This checklist is the release gate between the control-plane work and enabling Android guests. Passing CI does not prove that an Android guest can boot on a particular host.

## 0. Host prerequisites

Record the host OS, kernel, CPU architecture, available RAM, free disk, virtualization support, Android SDK/emulator versions, and ADB version.

For a Linux KVM host, verify that:
- the host is x86_64;
- KVM is available and usable by the account running the host agent;
- the Android emulator and ADB executables are installed;
- at least one test AVD exists and its system image is present;
- the host has enough free memory and disk for the configured guest profile.

Do not treat an SDK directory by itself as proof that the emulator is installed. Do not mark a host runtime-ready when any required probe fails.

Run the read-only readiness check from the repository root:

```bash
python scripts/check_android_runtime.py --workspace .
```

To point it at a non-default SDK installation:

```bash
python scripts/check_android_runtime.py --workspace . --sdk-root "$ANDROID_SDK_ROOT"
```

The command prints a JSON report, lists blockers on standard error, exits 0 only when runtime prerequisites are present, and exits 1 when the host is not ready. It does not launch an emulator or change host settings.

## 1. Single-guest launch

1. Register one test host with a deliberately small capacity limit.
2. Enqueue one non-production test profile.
3. Start the host agent and capture its structured output.
4. Confirm that the worker claims exactly one lease and starts exactly one guest process.
5. Confirm that the guest reaches the configured boot-readiness probe before the lease is acknowledged as running.
6. Confirm that the coordinator reports the lease as running and that the host agent renews it.
7. Capture a screenshot through the host-scoped screenshot relay, if configured.

Record startup duration, peak RAM, disk growth, emulator command line (with secrets removed), and any warnings.

## 2. Failure and recovery

Run these checks only with a disposable test profile:

- **Process absent:** remove the test guest process while its lease is active. The next recovery pass must release/requeue the lease; it must not claim that the guest is running.
- **Agent restart, guest alive:** restart only the host agent. It must discover the host's leases and reattach to the existing guest process without starting a duplicate.
- **Agent restart, guest absent:** restart the host agent after the guest process has exited. It must release/requeue the stale lease.
- **Inspection unavailable:** simulate an adapter that cannot inspect process state. Recovery must remain blocked and retry later; it must not adopt the guest based only on coordinator state.
- **Coordinator unavailable:** confirm that the agent does not dispatch new work without a successful coordinator heartbeat.

Check process counts before and after each test to detect duplicate launches.

## 3. Resource and stability test

After one guest passes, increase concurrency gradually (for example 1, then 2, then 4) while recording:
- guest boot success rate and startup duration;
- host CPU, memory, and disk use;
- guest process count and unexpected exits;
- lease renewals, recovery outcomes, and queue wait time.

Stop increasing concurrency if the host swaps heavily, runs out of disk, misses lease renewals, or exhibits unstable guest boots. Set host capacity from measured safe limits, not from the desired fleet size.

## 4. VPN validation gate

Do not attach VPN profiles to production guests until the single-guest runtime gate passes. The first VPN test must use a disposable guest and one WireGuard profile stored outside the repository and database.

Verify tunnel state and actual egress independently. Confirm that DNS and guest traffic fail closed when the tunnel is down. Never expose private keys in logs, screenshots, API responses, the dashboard, SQLite, or Git history.

VPN functionality is for privacy and network security; it must not be used to bypass game enforcement, bans, access controls, rate limits, or regional restrictions.

## 5. Fleet rollout gate

A successful single-guest test does not establish 160-guest capacity. Validate resource use and stability at each concurrency step on the actual provisioned host. Only advertise a supported active limit after a sustained load test. The 500-profile registry limit remains separate from active guest capacity.

## Test record

For each run, record:
- date and host identifier;
- OS/kernel and CPU architecture;
- emulator/ADB versions and AVD/system-image identifier;
- host capacity advertised to the scheduler;
- concurrency tested and duration;
- pass/fail for launch, readiness, screenshot, restart recovery, and failure handling;
- measured peak CPU/RAM/disk;
- links to redacted logs and any follow-up issue.

Never include API tokens, lease tokens, VPN private keys, or personal account credentials in the test record.

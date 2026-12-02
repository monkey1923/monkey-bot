# Linux emulator host agent

Run this agent on each Linux machine intended to host Monkey Bot's Docker Android emulator containers. It is **not** run on the Chromebook or mobile dashboard client.

The agent is read-only: it checks CPU count, /proc/meminfo, home-volume disk space, /dev/kvm access, Docker daemon reachability, and the count of containers with the com.monkey-bot.managed=true label. It sends one heartbeat to the control plane and repeats every 30 seconds. It does not create, start, stop, or delete containers, and it does not access game/account credentials.

## Configure one host

The provider name must exactly match a provider registered by the control plane. For Docker contexts, that is normally docker-android-<context-name>.

```bash
export MONKEY_BOT_CONTROL_PLANE_URL="https://your-control-plane.example"
export MONKEY_BOT_API_TOKEN="your-control-plane-api-token"
export MONKEY_BOT_PROVIDER_NAME="docker-android-emulator-host-01"
python3 scripts/report_emulator_host.py --once
```

After confirming the first report appears in the dashboard, run continuously:

```bash
python3 scripts/report_emulator_host.py --interval 30
```

The URL must use HTTPS. Plain HTTP is accepted only for localhost development. Keep the token in a protected environment file or secret manager; do not commit it to Git or put it in screenshots. The heartbeat endpoint uses the same bearer token as the current control-plane API. Use a trusted network and TLS. A separate scoped host-agent credential is a future hardening item.

## Dashboard and interpretation

The dashboard's **Connected emulator hosts** table displays the latest report. Reports older than 90 seconds are marked stale. A stale report means the host agent stopped reporting; it does not prove the host itself is powered off.

A heartbeat is monitoring telemetry, not a capacity certification. Automatic Docker-host placement now requires a fresh (90 seconds or newer), online heartbeat with both KVM and Docker reported available, in addition to the provider adapter's live managed-container count and configured per-host limit. Hosts with missing, stale, or degraded reports are excluded. Reported CPU, RAM, and disk values are displayed for operators but are not yet used to calculate safe emulator density or allocate capacity. A successful heartbeat does not prove Android boot, Play Store availability, Ant Legion compatibility, or 160-instance capacity.

# Monkey Bot

**An open-source project for remote Android environment management and account organization.**

Monkey Bot is being developed as a browser-accessible control center for managing persistent remote Android environments, tracking game accounts, and organizing permitted in-game activity.

## Current development status

The runtime scheduler supports an uncapped profile registry by default, a configurable global active ceiling (500 by default in the supplied environment template), and optional per-workspace profile and active quotas. Set `MONKEY_BOT_PROFILE_CAPACITY` only when an operator deliberately wants a global profile cap; leaving it unset permits profiles beyond 500. `MONKEY_BOT_ACTIVE_LIMIT` is a concurrency safety ceiling, not a promise that one host can run that many guests. Actual concurrency is constrained by connected hosts' measured CPU, memory, storage, managed AVD inventory, and runtime readiness. Profiles can be registered and left unassigned until an account is ready.

The current core includes:

- FastAPI service with a public health endpoint and authenticated data APIs.
- SQLite account and Android-instance registry, including additive schema migrations.
- Account-to-instance assignments with database-enforced one-active-assignment limits, release controls, retained assignment history, active-account-only checks, and online-instance-only assignment checks.
- Browser dashboard for registering accounts and instances, viewing records, managing lifecycle statuses, and viewing connection diagnostics. The dashboard refreshes diagnostics manually or every 60 seconds while visible.
- Account activity log for stamina, rallies, event points, upgrades, and notes, with timezone-aware ISO 8601 timestamps.
- Activity summary endpoint with grouped counts, summed amounts, and latest activity timestamps.
- Host heartbeat API and Linux-side heartbeat client.
- Separate Android runtime heartbeat API and a Python client intended for Termux. The client checks for Android environment markers and refuses to start on an ordinary Linux/ChromeOS environment. This is a best-effort platform check, not proof that the game is running.
- Guided Termux installer that can create a Termux:Boot launcher. Automatic startup requires the separate Termux:Boot app to be installed and opened once.

The host heartbeat and Android runtime heartbeat are intentionally separate: a host check-in does not verify that Android itself is running. Neither heartbeat client controls the game.

**Not implemented yet:** Android VM provisioning, automatic instance lifecycle control, persistent rotation queues/workers, per-instance VPN integration, and scheduling/notification workers. Hosting is not assumed to be provisioned. No live VPS or Android instance has been verified.

## Run locally

Requires Python 3.10 or newer.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Generate a strong token and export it in your shell before starting the app:
export MONKEY_BOT_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uvicorn app.main:app --reload
```

Set `MONKEY_BOT_ACTIVE_LIMIT` in `.env` (or the process environment) to configure the global active-guest ceiling. The supplied `.env.example` sets it to 500; the application fallback is also 500. `MONKEY_BOT_PROFILE_CAPACITY` is optional: leave it unset for an uncapped profile registry, or set a positive integer to impose a deliberate global cap. Workspace owners can additionally configure optional workspace-specific profile and active quotas. None of these limits forces a host to run that many guests: the scheduler also enforces each host's reported CPU, memory, storage, managed AVD count, heartbeat, and readiness. Profiles do not need game accounts assigned to be created or queued.

Open `http://127.0.0.1:8000/` for the dashboard, `http://127.0.0.1:8000/docs` for interactive API documentation, and `http://127.0.0.1:8000/health` for the health check.

Install the development dependencies and run tests with:

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

GitHub Actions runs the same test command on pushes and pull requests.

## Scheduled maintenance

Run the stale-instance check manually:

```bash
python scripts/reconcile_instance_health.py --stale-after-seconds 300
```

To run it every five minutes with cron, add an entry using the absolute path to the project and its virtual-environment Python executable:

```cron
*/5 * * * * /absolute/path/to/monkey-bot/.venv/bin/python /absolute/path/to/monkey-bot/scripts/reconcile_instance_health.py --stale-after-seconds 300
```

The command prints a JSON summary. Configure the scheduler only after the database path and runtime environment are set correctly.

### Automatic runtime lease reconciliation

The coordinator exposes an administrator-only maintenance operation for expired runtime leases. Run it periodically from a trusted machine with network access to the coordinator:

```bash
export MONKEY_BOT_URL="https://your-secure-monkey-bot-host"
export MONKEY_BOT_API_TOKEN="your-fleet-admin-token"
python scripts/reconcile_runtime_leases.py
```

The command uses HTTPS for remote coordinators (HTTP is accepted only for loopback development), does not print the bearer token, and reports how many expired leases were reconciled. It can also be scheduled with cron on a secured operator machine. Store the admin token in a root/user-restricted environment file rather than embedding it in the crontab.

**Recovery safety:** expired `starting` leases are returned to the queue with a retry cooldown. Expired `running` leases are changed to `orphaned` and continue reserving capacity. They are never automatically reassigned, because a disconnected host may still have the emulator running. Requeue an orphan only after the former host's guest has been confirmed stopped, using the administrator-only orphan recovery endpoint. A host showing offline in the fleet snapshot is a signal to investigate, not proof that its guests have shut down.

### Transient Android guest health failures

Guest health checks distinguish an absent emulator process from a temporary Android/ADB failure. By default, a guest is allowed **three consecutive non-process health failures** before the worker attempts to stop it and release its lease. A successful health check resets the counter. A process confirmed absent is handled immediately. If the stop operation itself fails, the guest is quarantined and keeps its capacity reserved.

These host settings are configurable in `config/host-agent.example.json`:

- `health_check_interval_seconds`: minimum interval between probes for one guest (default `60`).
- `max_health_checks_per_tick`: maximum probes per worker tick (default `4`).
- `max_consecutive_health_failures`: consecutive Android/ADB failures before attempting recovery (default `3`).

This is a short transient-failure grace period, not a guarantee that every unresponsive Android guest will recover. Operators can lower the threshold for faster failure handling or raise it for unstable ADB links; lease renewal still must succeed during the grace period.

## API

- `GET /health`
- `POST /api/accounts`, `GET /api/accounts`, and `PATCH /api/accounts/{account_id}/status` (`active`, `paused`, or `archived`)
- `POST /api/instances`, `GET /api/instances`, `PATCH /api/instances/{instance_id}/status` (`planned`, `provisioning`, `online`, `offline`, or `error`), `POST /api/instances/{instance_id}/heartbeat` (host agent), and `POST /api/instances/{instance_id}/runtime-heartbeat` (Android-side component); `POST /api/instances/health/reconcile` (optional `stale_after_seconds`, 30–86400; defaults to 300)
- `POST /api/assignments` (requires an active account and online instance), `GET /api/assignments`, `POST /api/assignments/{assignment_id}/release`, and `GET /api/assignments/history` (optional `limit`, 1–500)
- `POST /api/activity` and `GET /api/activity` (optional `account_id`, `limit` query parameters)
- `GET /api/activity/summary` (optional `account_id` query parameter)
- `GET /api/runtime/scheduler` (fleet profile/host status) and `GET /api/runtime/capacity-estimate` (query parameters: `platform`, `cpu_slots`, `memory_mb`, `storage_mb`; returns a planning estimate from healthy matching hosts, not a performance guarantee)

Activity types: `stamina`, `rally`, `event_points`, `upgrade`, and `note`.

Set `MONKEY_BOT_API_TOKEN` to a long, random secret before starting the service. The dashboard asks for this token and keeps it only in the current browser tab's session storage. Requests to `/api/*`, `/docs`, `/redoc`, and `/openapi.json` require an `Authorization: Bearer <token>` header. If the token is unset, protected endpoints fail closed with HTTP 503. `/health` remains public for uptime checks. Use HTTPS before any remote access, and do not commit the token.

The registry stores account labels and optional reference text only. Do not put game passwords, email passwords, recovery codes, verification codes, VPN credentials, or access tokens in account records or notes.

## Android host preflight (read-only)

Before starting the Linux runtime host agent, run:

```bash
python scripts/run_host_agent.py --config config/host-agent.example.json --check
```

The report includes the discovered Android Emulator and ADB executables, configured AVDs, CPU/RAM/disk planning bounds, KVM accessibility, host architecture, and explicit readiness blockers. The preflight does not install packages, download system images, create AVDs, or launch guests. The check exits successfully only when the emulator executable, ADB executable, and at least one AVD are available. Missing KVM is reported separately as a hardware-acceleration blocker; a positive resource estimate is not a load test or a promise that the host can run a particular fleet size.

## Enrolling a remote runtime host

Fleet administrators can create a one-use enrollment code for a named host:

- `POST /api/admin/runtime/hosts/{host_id}/enrollment-code` — admin bearer token required; returns a code that expires after 30 minutes. Creating a replacement revokes any unused code for that host.
- `POST /api/runtime/hosts/enroll` — submit `{ "host_id": "...", "enrollment_code": "..." }`; the code is consumed atomically and the response contains a host-scoped bearer token. The enrollment endpoint is public by design, but possession of the high-entropy, host-bound, expiring code is required.
- Store the returned token only in the host's secret environment as `MONKEY_BOT_HOST_TOKEN`. It is shown once; an administrator can rotate or revoke host credentials from the protected credential endpoints.
- The enrolled host registers and heartbeats only as its own host ID. It can claim work only through `POST /api/runtime/hosts/{host_id}/claim`; global fleet scheduling and host credential administration remain administrator-only.

The host agent must still pass the Linux/x86_64, KVM, emulator, ADB, AVD, memory, disk, and adapter readiness checks before it can advertise schedulable capacity. Enrollment authenticates a host identity; it does not prove that the machine is trustworthy or ready.

A host can save its one-time enrollment credential without placing it on the command line:

```bash
python scripts/enroll_runtime_host.py \
  --coordinator https://YOUR-MONKEY-BOT-SERVER \
  --host-id YOUR-HOST-ID
```

The script prompts for the enrollment code and creates `~/.config/monkey-bot/host-token.env` with owner-only permissions. It refuses to overwrite an existing secret file. Load the file into the agent process before launch (for example, `set -a; . ~/.config/monkey-bot/host-token.env; set +a`). Keep this file out of source control and backups that are not protected.

The host agent can read that file directly, so there is no need to export the raw token manually. Start it with `MONKEY_BOT_HOST_TOKEN_FILE=~/.config/monkey-bot/host-token.env python scripts/run_host_agent.py --config config/host-agent.example.json`, or set `host_token_file` in the host configuration. The agent rejects symlinks and token files readable by group/other users. An explicitly set `MONKEY_BOT_HOST_TOKEN` environment variable takes precedence.

### Install the Android runtime host agent as a systemd service

After enrolling the host and editing a dedicated host configuration with its real `host_id`, `coordinator_url`, SDK paths, and resource settings, install the runtime agent service:

```bash
sudo bash scripts/install_runtime_host_service.sh
```

Optional arguments: `--config /absolute/path/to/host-config.json` and `--python /absolute/path/to/python`. The installer uses the repository's `.venv/bin/python` when present, otherwise `python3`. It refuses to run the agent as root, installs a systemd unit for the invoking user, enables start-at-boot, restarts after process failures, and sends SIGTERM for graceful shutdown. The service reads the private enrollment token file directly; it does not place the token in the unit file. Keep the host's Android SDK and AVD data accessible to the service user.

Check service health and logs:

```bash
sudo systemctl status monkey-bot-runtime-host
sudo journalctl -u monkey-bot-runtime-host -f
```

This installer manages the Linux process only. It does not install systemd, provision Android/KVM, create an emulator image, or prove that a guest can boot. A service showing `active` means the agent process is running; verify the coordinator's host readiness and a real guest boot separately. To stop and disable it, run `sudo systemctl disable --now monkey-bot-runtime-host`.

## Host heartbeat agent (Linux prototype)

A small Python check-in client is available at `scripts/instance_heartbeat.py`. It reports host-side instance health only; it does not automate or interact with the game. It requires Python 3.10+ and the standard library.

Generate a per-instance token from that instance's dashboard control, then configure the agent using environment variables:

```bash
export MONKEY_BOT_URL="https://your-secure-monkey-bot-host"
export MONKEY_BOT_INSTANCE_ID="your-instance-id"
export MONKEY_BOT_HEARTBEAT_TOKEN="the-one-time-token-from-the-dashboard"
export MONKEY_BOT_HEARTBEAT_INTERVAL="60"
python scripts/instance_heartbeat.py
```

The agent checks in every 60 seconds by default and retries on the next interval after failures. Remote URLs must use HTTPS; plain HTTP is accepted only for localhost/loopback development. Rotating the token in the dashboard invalidates the previous token.

## Android-side runtime check-in (Termux prototype)

The separate `scripts/android_runtime_heartbeat.py` client can run inside an Android environment that has Python available (for example, Termux). Its entry point checks for Android environment markers before starting. It verifies only that this Python process can reach the API from an Android-marked environment; it does not prove the game app is open, automate gameplay, or provide a native Android service.

For a guided Termux setup, put `install_termux_runtime.sh` and `android_runtime_heartbeat.py` in the same directory on the Android device, then run:

```bash
bash install_termux_runtime.sh
```

The installer creates a launcher under `~/.termux/boot/`. Run the generated launcher once to start check-ins immediately. To start automatically after device reboot, install and open the separate Termux:Boot app once. The launcher uses `termux-wake-lock` when available and writes logs under `~/.local/share/monkey-bot/runtime.log`. Android battery management may still stop background activity; configure the device's battery settings as needed.

**Credential-storage limitation:** the current guided Linux and Termux installers save the per-instance heartbeat token in owner-restricted environment files (root-only on Linux; mode 0600 in Termux), but those files are not application-level encrypted. Treat these installers as development prototypes only. Do not use them for a sensitive or public deployment until OS-backed encrypted secret storage is implemented. The server stores only a SHA-256 hash of each instance token. Never commit tokens or paste them into shared logs.

## Run the host agent as a Linux service (systemd)

For a Linux host that uses systemd, run the included guided installer from the root of a checked-out Monkey Bot repository:

```bash
sudo bash scripts/install_heartbeat_service.sh
```

It checks for systemd and Python 3.10+, creates the restricted `monkeybot` system user if needed, installs the standard-library agent, and prompts for the HTTPS endpoint, instance ID, and one-time instance token (the token prompt does not echo). Check it with:

```bash
sudo systemctl status monkey-bot-heartbeat
sudo journalctl -u monkey-bot-heartbeat -f
```

The installer does not provision a VM, install Android, or deploy the Monkey Bot API. Run it only on the intended Linux host after the API endpoint is deployed behind HTTPS. Its current environment-file credential handling is a prototype and is not encrypted at application level; see the credential-storage limitation above.

## Multi-player / multi-workspace direction

Monkey Bot is intended to support multiple independent players, not just one operator. The planned model is a shared service with separate player workspaces:

- Each player has an individual login and belongs to one or more workspaces.
- Workspace owners can invite other players and assign owner, admin, or member roles.
- Accounts, emulator profiles, assignments, activity, and task data are scoped to a workspace so one player cannot view or change another player's records.
- Players can connect their own devices/hosts, while the service can schedule guests across the hosts they are authorized to use.
- A player can create and run empty emulator profiles without attaching a game account.
- Shared hosting capacity, per-player quotas, and usage reporting will be explicit controls rather than hidden assumptions.

The database now has workspace, user, membership, invitation, and per-player API-token tables. Existing single-user records are migrated into a default workspace. Initial player registration and login endpoints are implemented with PBKDF2 password hashes, opaque randomly generated bearer tokens stored as hashes, token revocation, and a player identity/workspace listing endpoint. Public registration is disabled by default with `MONKEY_BOT_ALLOW_SIGNUP=false`. **Important:** player tokens are deliberately restricted to identity/workspace endpoints until all business APIs enforce workspace isolation. Player login is not yet a finished public multi-player product; invitations, role enforcement, workspace-scoped business APIs, per-player host permissions, quotas, rate limiting, and the multi-player dashboard remain outstanding. Do not expose this prototype to the public internet.

## Security status

Bearer-token authentication currently protects API data routes and API documentation with a single shared admin token. The workspace tables are not yet connected to request authorization, so they do not provide player data isolation today. Per-instance and runtime-host tokens are separately scoped for their respective agents. Local client installers still need encrypted OS-backed secret storage before production use. Keep the service local until login, workspace authorization, HTTPS, firewall restrictions, secure secret handling, rate limits, and deployment hardening are configured. Never expose it directly to the public internet.

## Planned stages

1. Core registry and configuration (implemented).
2. Browser dashboard (initial local version implemented; syntax fix merged).
3. Account activity and event tracking (initial logging implemented).
4. Account and instance lifecycle management (statuses, assignment release/history, and connection diagnostics implemented).
5. Multi-workspace database foundation (implemented); login, invitations, roles, and tenant isolation (next).
6. Android runtime provisioning and safe remote access.
7. Bounded instance rotation with persistent queue/recovery and verified lifecycle control.
8. Per-instance VPN configuration and health monitoring.
9. Scheduling, notifications, player quotas, usage reporting, and additional permitted task workflows.

## Design principles

- Modular and expandable.
- Secure account management; secrets must not be stored in plaintext.
- Persistent remote environments.
- Transparent, documented development.
- Respect applicable game rules and service terms; no bypassing access controls or platform protections.

## License

GNU General Public License v3.0 (GPL-3.0).

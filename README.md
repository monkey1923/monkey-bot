# Monkey Bot

> **Current capacity target (Dec 2026):** Monkey Bot is being designed to manage up to **500 total persistent virtual Android instances**, while limiting active rotation to **160 simultaneous instances for the initial operating phase**. The registry supports 500 instance records; that is the management ceiling, not proof that all 500 Android environments have been provisioned. The worker and API currently cap active concurrency at 160. Provisioning and retaining 500 real environments requires sufficient storage and multiple tested Linux emulator hosts; actual active capacity remains limited by verified provider-backed Android runtimes and measured host resources. No cloud capacity is provisioned automatically, and no Ant Legion gameplay handler is complete yet. The dashboard is browser-based and responsive for iPhone Safari and Android Chrome.

**An open-source project for remote Android environment management and account organization.**

Monkey Bot is being developed as a browser-accessible control center for managing persistent remote Android environments, tracking game accounts, and organizing permitted in-game activity.

## Current development status

The current core includes:

- FastAPI service with a public health endpoint and authenticated data APIs.
- SQLite account and Android-instance registry, including additive schema migrations.
- Per-account operating plans: daily activity is enabled by default for every account; nest building is opt-in per account with a target up to 48; Queen level can be recorded separately from the selected milestone target (15, 24, 37, or 40). These settings organize priorities only and do not yet automate game actions.
- Account-to-instance assignments with database-enforced one-active-assignment limits, release controls, retained assignment history, active-account-only checks, and online-instance-only assignment checks.
- Browser dashboard for registering accounts and instances, viewing records, managing lifecycle statuses, and viewing connection diagnostics. The dashboard refreshes diagnostics manually or every 60 seconds while visible.
- Installable progressive web app shell for iPhone Safari and Android Chrome, with a manifest, app icon, and service worker. The service worker caches only the static app shell; authenticated `/api/` responses and other data routes are never cached. Install it from the browser's Add to Home Screen / Install App option.
- Account activity log for stamina, rallies, event points, upgrades, and notes, with timezone-aware ISO 8601 timestamps.
- Seven-day Showdown tracking with a fixed 2,400-point target per nest, batch progress updates for up to 500 nests, and recommendations for up to 5,760 nests from fresh, operator-confirmed board snapshots. R4s retain in-game board control; Monkey Bot never claims or clears quests.
- Activity summary endpoint with grouped counts, summed amounts, and latest activity timestamps.
- Host heartbeat API and Linux-side heartbeat client.
- Separate Android runtime heartbeat API and a Python client intended for Termux. The client checks for Android environment markers and refuses to start on an ordinary Linux/ChromeOS environment. This is a best-effort platform check, not proof that the game is running.
- Guided Termux installer that can create a Termux:Boot launcher. Automatic startup requires the separate Termux:Boot app to be installed and opened once.

The host heartbeat and Android runtime heartbeat are intentionally separate: a host check-in does not verify that Android itself is running. Neither heartbeat client controls the game.

**Still not implemented or verified:** a compatible production Android host, 500 persistent provisioned Android profiles, 160 real simultaneous emulator sessions, Ant Legion sign-in, verified game-screen recognition/OCR, and working daily collection, training, Queen-upgrade, or rally handlers. The provider lifecycle adapter and bounded rotation worker are implemented as development foundations, but no live host or game session has been verified. Per-instance VPN integration and external notification delivery are outstanding. An opt-in background heartbeat monitor and in-app notification center are implemented; queued alerts are not sent by push, SMS, or email. No cloud capacity is provisioned automatically.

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

Open `http://127.0.0.1:8000/` for the dashboard, `http://127.0.0.1:8000/docs` for interactive API documentation, and `http://127.0.0.1:8000/health` for the health check.

Install the development dependencies and run tests with:

```bash
pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

GitHub Actions runs the same test command on pushes and pull requests.

## Chromebook, Android, and iPhone access

The control center is a responsive web app/PWA and can be opened from a Chromebook, Android phone, or iPhone. Installation steps, security requirements, and the distinction between the mobile control screen and the Linux emulator host are documented in [Mobile access](docs/MOBILE_ACCESS.md).

For a read-only check of whether the Chromebook's Linux environment can host accelerated emulators, run `python3 scripts/check_emulator_host.py`. See [Emulator host readiness](docs/EMULATOR_HOST_CHECK.md) for the device-role breakdown and what the results mean.

### Emulator host preflight

The authenticated `GET /api/provider-host-status` endpoint reports Docker
daemon availability, KVM device access, and minimum memory/disk blockers from
a configured Docker Android provider. The dashboard displays these results.
A passing result means only that minimum single-emulator checks passed; it is
not a benchmark, concurrency guarantee, or evidence that 160 emulators can run
on that host. The API reports no host as configured when no adapter exposes
live host diagnostics.

### Persistent host inventory and agent heartbeats
Install and run the Linux reporter using the [Emulator host agent guide](docs/EMULATOR_HOST_AGENT.md). The reporter is a read-only service and does not provision containers.


A configured host agent can report its latest measurements through the
authenticated `POST /api/provider-hosts/heartbeat` endpoint. The provider name
must already be registered on the control plane. Reports include status,
logical CPU count, total/available memory and disk, KVM/Docker availability,
active container count, and a small optional details object. The dashboard
reads `GET /api/provider-hosts`; reports older than 90 seconds are marked
`stale`. These records are monitoring data, not proof that an emulator is
healthy or that the reported capacity is safe to allocate. The current
heartbeat endpoint uses the control-plane API bearer token and must only be
called over HTTPS from trusted hosts. A standalone host-agent service and
automatic placement based on heartbeat metrics are not implemented yet.

### Bounded emulator provisioning API

The authenticated `POST /api/instances/provision-batch` endpoint accepts
between one and five already-registered instance IDs per request. It rejects
duplicate IDs and checks a provider's advertised hard instance limit before
creating resources. Results are reported per instance so a partial provider
failure is visible. This is deliberately a small batch size until a real host
has been benchmarked; it does not claim or assume capacity for 160 live
emulators. The endpoint provisions emulator resources only—it does not install
Ant Legion, sign in to accounts, or verify gameplay.

Single-instance and batch provisioning also accept `provider_name: "auto"`.
Monkey Bot then selects the least-loaded configured real host with known free
capacity and makes a fresh placement decision for each instance in a batch.
Docker hosts are skipped if their live managed-container count cannot be read, or if they lack a fresh (90-second) online heartbeat reporting both KVM and Docker available.
The authenticated `GET /api/providers/capacity` endpoint reports per-host
persisted allocations, live container counts, and remaining slots. Provisioning reservations are counted transactionally against both
each provider's configured limit and the global 500-real-emulator ceiling, so
parallel requests cannot simply overbook the same database-tracked fleet slots.
The capacity response includes provisioned, in-flight, and remaining fleet totals.



## Android emulator platform (the BlueStacks / LDPlayer-style layer)

Monkey Bot is intended to create and manage its own Android emulators; it does
not require the user to already own or connect 160 Android phones. The current
first backend is Docker Android: one persistent Android emulator per managed
container, with its data kept in a Docker volume.

For a multi-host fleet, configure Docker CLI contexts on the control-plane host
(one context per Linux Docker/KVM host), then set
`MONKEY_BOT_ENABLE_DOCKER_ANDROID=1` and
`MONKEY_BOT_DOCKER_ANDROID_CONTEXTS=emulator-host-01,emulator-host-02`.
Monkey Bot registers each context as a separate provider (for example,
`docker-android-emulator-host-01`) and enforces
`MONKEY_BOT_DOCKER_MAX_INSTANCES` independently on each host (default 4).
Each context must already be configured and reachable by the service account.
For remote contexts, local KVM/RAM/disk readings are deliberately not presented
as remote-host facts; remote KVM is validated when Docker creates an emulator
container. Remote capacity still requires host-side monitoring and load tests.
 The default image is the
Google Play-enabled Android 14 image
The emulator device profile defaults to `Samsung Galaxy S10` and can be
changed with `MONKEY_BOT_ANDROID_DEVICE_PROFILE` (for example, `Pixel 7`).
`budtmo/docker-android:emulator_playstore_14.0`; the image can be overridden
with `MONKEY_BOT_ANDROID_IMAGE`. Google Play availability does not guarantee
that a particular game will install or run, so Ant Legion compatibility must
be tested on a single emulator before scaling.

This is an emulator-management foundation, not a clone of the proprietary
BlueStacks or LDPlayer desktop applications. It still needs a dedicated
Linux host with Docker and working KVM hardware virtualization. ChromeOS
Crostini and an ordinary Chromebook should not be assumed to expose KVM or
support a large emulator farm. Android's own emulator documentation confirms
that accelerated Linux emulation relies on KVM; without acceleration,
performance is unsuitable for assuming 160 concurrent game sessions.

The implemented Android runtime foundation now includes persistent
container creation, start/stop, Android framework boot polling, Play Store
package-presence checks, screenshots and ADB control through Docker contexts.
The authenticated `GET /api/instances/{id}/android-status` endpoint reports
Android boot and Play Store presence separately; Play Store presence is not a
claim of certification or Ant Legion compatibility. Android startup waits up
to `MONKEY_BOT_ANDROID_BOOT_TIMEOUT_SECONDS` (default 180 seconds). The
dashboard can check Android readiness and launch the Play Store using the
authenticated `POST /api/instances/{id}/launch-app` endpoint. Operators can
upload a trusted APK (maximum 200 MiB) through the dashboard; the backend
copies it into the selected emulator, runs `adb install -r`, and removes the
temporary container copy. The upload is bounded and temporary, but operators
must only install APKs from trusted sources. The dashboard's authenticated
live-screen preview supports calibrated operator taps and bounded manual text
entry for first-run setup. Text entry is validated and not written to the
application database; operators should enter credentials themselves and avoid
sharing them in chat. The screen inspector includes refresh, Back/Enter/Delete/
Tab keys, and a package-name launcher for any installed app. Screen taps account
for letterboxing so the selected point maps to the actual Android display.
Google sign-in and first-run game setup remain manual in the emulator. These
controls provide operator-driven setup, not unattended game-play automation.
The next Android milestone is an end-to-end real-host test and verified Ant
Legion installation/launch before any fleet scaling. Android boot and Play
Store package presence are reported separately from `game_ready`; the latter
intentionally remains false until the actual game has been installed and
verified on a real emulator.

We must benchmark one emulator, then a small batch, before
setting any real 160-session capacity. No emulator host is currently connected
or provisioned by this repository.

## Showdown fleet operations

Open `/showdown.html` from the main control center. Create a seven-day event, record nest progress in batches of up to 500, and calculate quest recommendations for batches of up to 5,760 nest IDs. The target is fixed at 2,400 points per nest.

To record the board, enter one currently visible offer per line as `quest name | points`, then explicitly confirm that the snapshot is complete. Recommendations use only offers observed in the last five minutes. To record a board that R4s have cleared and verified empty, leave the offer list blank and submit the explicitly confirmed empty snapshot; previous offers are then marked unavailable. Recommendations are independent per nest and do not reserve an offer; the same visible offer may appear for multiple nests, so an R4/operator must re-check availability before each in-game action.

This is a coordination and recommendation tool, not a board-control bot. R4s retain responsibility for keeping the in-game board available and for all quest actions. Monkey Bot does not claim, clear, accept, or collect Showdown quests or rewards. OCR, if used separately, must be checked by an operator before its values are submitted as a confirmed snapshot.

## Bounded instance rotation (queue and planning)

The rotation planner supports up to 500 saved instance IDs. The current worker target is 160 simultaneous environments; API reservations accept a configurable ceiling from 1 to 160.
The persistent queue stores account/instance task assignments, task type
(`daily`, `upgrade`, or `rally`), priority (1–10), due time, and lifecycle status.
The browser interface is available at `/rotation.html` and is linked from the
main control center.

API endpoints:

- `PATCH /api/accounts/{account_id}/plan` — configure daily coverage, opt-in nest building (up to 48), current Queen level, and milestone target (15, 24, 37, or 40).
- `POST /api/rotation/plan` — generate deduplicated daily tasks for assigned active accounts and upgrade tasks only for accounts selected for nest building or whose recorded Queen level is below target. This creates queue records only; it does not execute gameplay.
- `POST /api/rotation/queue` — add a task.
- `GET /api/rotation/queue` — inspect tasks (optional `status_filter`).
- `POST /api/rotation/reserve` — atomically reserve due tasks within a 1–160
  concurrency ceiling.
- `POST /api/rotation/queue/{item_id}/heartbeat` — renew a live reservation's
  15-minute lease.
- `PATCH /api/rotation/queue/{item_id}` — pause, requeue, or complete a task.

Reservations have a 15-minute lease. Expired reservations are returned to the
queue when the worker next checks the queue. The opt-in rotation worker starts
already-provisioned provider-backed environments with due work, accounts for
booting sessions against its concurrency ceiling, and dispatches at most one
task per instance at a time. It rechecks the provider's live state and a fresh
Android runtime heartbeat immediately before calling a task handler. Lease renewal
continues while a handler is running. A handler may return a mapping with
`status="completed"`, `status="retry"`, or `status="needs_review"`.
Retry outcomes use the bounded exponential backoff; exceptions are recorded
in `last_error` and increment `attempt_count`, with a pause after five
failures. A `needs_review` outcome pauses immediately without consuming a
retry, records the reason, and stops the Android instance so uncertain screens
are never treated as completed gameplay. A normal return (including `None`)
remains a completed outcome for backward compatibility.

The scheduler is opt-in with `MONKEY_BOT_ENABLE_ROTATION_WORKER=1`.
Set `MONKEY_BOT_ENABLE_DAILY_OBSERVATION_HANDLER=1` to register the
observation-only daily handler. It does not tap or swipe; with no configured
signatures it safely pauses tasks for operator review. Review evidence is
stored in `rotation_observations` and is available from the authenticated
`GET /api/rotation/queue/{item_id}/observations` endpoint.
Optional settings are `MONKEY_BOT_ROTATION_MAX_CONCURRENT` (1–160),
`MONKEY_BOT_ROTATION_INTERVAL_SECONDS` (5–300), and
`MONKEY_BOT_STOP_AFTER_TASK` (defaults to false). The observation-only daily
handler is registered only when
`MONKEY_BOT_ENABLE_DAILY_OBSERVATION_HANDLER=1`. Optional
`MONKEY_BOT_SCREEN_SIGNATURES` supplies operator-verified screen signatures
as a JSON array, for example:

```json
[
  {
    "state": "daily_rewards",
    "required_groups": [["Daily Rewards"], ["Claim", "Collect"]],
    "forbidden_phrases": ["Maintenance"]
  }
]
```

Each required group must have at least one matching phrase. All groups must
match, and ambiguous matches remain unknown. The configuration is limited to
20,000 characters and 50 signatures. With no signatures, every screen remains
unknown and the task pauses for review. The handler reads Android accessibility
labels and, when supported by the provider, captures a validated screenshot
fingerprint (dimensions, SHA-256, and timestamp) for operator review. The
rotation dashboard also includes a live screenshot inspector for a selected
verified, running Android instance; it sends no game input and displays the
current provider screenshot only in the browser. Even a recognized screen is
sent to operator review because no verified daily action workflow is
implemented. The handler does not tap, swipe, or infer coordinates. The screen-action policy is a separate fail-closed building block:
it rejects unknown or partial recognition, wrong-screen actions, and actions
not explicitly allowlisted for a recognized state. No production game
signatures or action rules are bundled. No Ant Legion sign-in, OCR, collection,
training, Queen upgrade, or rally automation is implemented. Do not treat a
queued task, recognized screen, or provider state as proof that gameplay ran.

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

## Provider-backed Android control

The provider adapter exposes lifecycle, diagnostics, and narrowly scoped input
operations for a real Android environment:

- `GET /api/providers` — list configured provider adapters.
- `POST /api/instances/{id}/provision`, `/start`, and `/stop` — manage a
  persistent provider resource.
- `POST /api/instances/provider/reconcile` — refresh provider-side state.
- `GET /api/instances/{id}/screenshot`, `/screen-observation`, and
  `/ui-text` — inspect a live Android display. The rotation dashboard offers
  live screenshot capture and a separate accessibility-text reader; labels
  are displayed as text, not interpreted as proof of a game state.
- `POST /api/instances/{id}/input/tap` with `{"x":120,"y":240}`.
- `POST /api/instances/{id}/input/swipe` with start/end coordinates and an
  optional duration in milliseconds.

Tap and swipe require a real (not simulated) provider resource, an online
instance with a runtime heartbeat no older than five minutes, a live provider
state of `running`, and validated display dimensions. Coordinates are pixel
coordinates and must fall inside the active display. These primitives do not
constitute an Ant Legion task handler: no guessed tap sequences, login flow, or
game-state assumptions are included. Keep the API behind HTTPS and its bearer
token; do not expose it directly to the public internet without an authenticated
front end.

## API

- `GET /health`
- `POST /api/accounts`, `GET /api/accounts`, and `PATCH /api/accounts/{account_id}/status` (`active`, `paused`, or `archived`)
- `POST /api/instances`, `GET /api/instances`, `PATCH /api/instances/{instance_id}/status` (`planned`, `provisioning`, `online`, `offline`, or `error`), `POST /api/instances/{instance_id}/heartbeat` (host agent), and `POST /api/instances/{instance_id}/runtime-heartbeat` (Android-side component); `POST /api/instances/health/reconcile` (optional `stale_after_seconds`, 30–86400; defaults to 300)
- `POST /api/assignments` (requires an active account and online instance), `GET /api/assignments`, `POST /api/assignments/{assignment_id}/release`, and `GET /api/assignments/history` (optional `limit`, 1–500)
- `POST /api/activity` and `GET /api/activity` (optional `account_id`, `limit` query parameters)
- `GET /api/activity/summary` (optional `account_id` query parameter)

Activity types: `stamina`, `rally`, `event_points`, `upgrade`, and `note`.

Set `MONKEY_BOT_API_TOKEN` to a long, random secret before starting the service. The dashboard asks for this token and keeps it only in the current browser tab's session storage. Requests to `/api/*`, `/docs`, `/redoc`, and `/openapi.json` require an `Authorization: Bearer <token>` header. If the token is unset, protected endpoints fail closed with HTTP 503. `/health` remains public for uptime checks. Use HTTPS before any remote access, and do not commit the token.

The registry stores account labels and optional reference text only. Do not put game passwords, email passwords, recovery codes, verification codes, VPN credentials, or access tokens in account records or notes.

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

## Security status

Bearer-token authentication protects API data routes and API documentation. This is a single shared admin token, not multi-user or role-based authorization. Per-instance tokens are stored as hashes on the server. Local client installers still need encrypted OS-backed secret storage before production use. Keep the service local until HTTPS, firewall restrictions, secure secret handling, and deployment hardening are configured. Never expose it directly to the public internet.

### Opt-in rotation worker scheduler (development foundation)

The API can run the bounded rotation worker on a background thread when
explicitly enabled. It is disabled by default and creates no provider resources
on its own. Configure it with:

```bash
export MONKEY_BOT_ENABLE_ROTATION_WORKER=1
export MONKEY_BOT_ROTATION_MAX_CONCURRENT=160
export MONKEY_BOT_ROTATION_INTERVAL_SECONDS=15
# Optional: stop each Android environment after its task instead of leaving it running.
export MONKEY_BOT_STOP_AFTER_TASK=1
```

The concurrency setting must be 1–160 and the polling interval 5–300 seconds. Starts and independent task handlers are dispatched concurrently using bounded thread pools. Actual concurrency cannot exceed the number of real provider-backed environments that have booted and passed Android runtime verification.
The worker performs its first tick immediately after startup, then waits for the
configured interval between subsequent ticks. The worker is stopped during
application shutdown. Its status is available at
`GET /api/rotation/worker` (requires the API bearer token). If the setting is
omitted, the endpoint reports `enabled: false`.

**Important:** no Ant Legion daily, Queen upgrade, or rally UI handlers are
registered yet. An enabled scheduler with no handlers is deliberately inert:
it will not wake Android instances, reserve queue items, or perform game
actions. The scheduler is an orchestration foundation, not a claim that
gameplay automation is ready. Do not enable it on a production host until
compatible Android runtime and game handlers have been validated.

### Screenshot and screen-state foundation

Provider-backed instances expose authenticated screenshot and screen-observation
endpoints. Captures are checked for PNG structure, bounded dimensions, and
agreement with Android display metrics before being returned. The generic
screen-state recognizer can classify supplied OCR/accessibility text only when
all configured evidence groups match unambiguously; otherwise it returns
`unknown`. It does not perform OCR, contain verified Ant Legion screen
signatures, or trigger taps. Those require real game captures and validation
against a compatible Android runtime.

The Docker Android adapter also exposes an authenticated
`GET /api/instances/{instance_id}/ui-text` endpoint. It reads Android's
accessibility hierarchy and omits password and editable text fields. This is
not OCR: games that draw their interface directly into a graphics surface may
return no useful labels. An empty result is reported as unavailable, not
classified as a game screen.

## Planned stages

1. Core registry and configuration (implemented).
2. Browser dashboard (initial local version implemented; syntax fix merged).
3. Account activity and event tracking (initial logging implemented).
4. Account and instance lifecycle management (statuses, assignment release/history, and connection diagnostics implemented).
5. Android runtime provisioning and safe remote access.
6. Bounded instance rotation with persistent queue/recovery and verified lifecycle control.
7. Per-instance VPN configuration and health monitoring.
8. Scheduling, notifications, and additional permitted task workflows.

## Design principles

- Modular and expandable.
- Secure account management; secrets must not be stored in plaintext.
- Persistent remote environments.
- Transparent, documented development.
- Respect applicable game rules and service terms; no bypassing access controls or platform protections.

## License

GNU General Public License v3.0 (GPL-3.0).


## Provider-neutral Android instance pool foundation

The pool policy is explicit: up to **500 managed instance records / persistent-environment target**, an initial active rotation ceiling of
**160 real Android environments**, and a default of **160**
simultaneous workers (operator-configurable from **1** up to **160**). These are separate
numbers: registered records are not proof that Android environments exist.

`app/providers.py` defines the provider adapter contract for provisioning,
starting, stopping, and checking persistent Android environments. A real
provider adapter must be implemented against that provider's documented API.
No provider credentials or account passwords belong in the registry.

The included `SimulatedAndroidProvider` is only an in-memory test double. It
explicitly reports `simulated=true`, has zero real capacity, and must never be
counted as a usable Android environment. `app/instance_pool.py` counts an instance as rotation-ready only when it
has a real provider resource and has passed an Android runtime check-in at
least once. A verified environment may be stopped between jobs and remains
in the persistent rotation pool. The separate online-now count measures
environments currently running. Planned records, simulated instances, and
unverified hosts never count as usable capacity.

**Current limitation:** the provider contract and an experimental
self-hosted Docker adapter are implemented, but no real Linux host has yet
been connected or tested. The adapter can create individual containers on a
user-managed Docker/KVM host; it does not automatically create 500 Android
environments, provide free cloud capacity, or execute Ant Legion game tasks.
A compatible image and a real host must be validated before any instance is
counted as usable capacity. Development and remote operation do not require
physical phones to remain connected to the Chromebook.


### Self-hosted Docker Android provider (experimental)

A self-hosted Linux host can opt in to the Docker lifecycle adapter by setting
`MONKEY_BOT_ENABLE_DOCKER_ANDROID=1`. The adapter creates one container and
one named data volume per registered instance, passes through the host KVM
device, and mounts the volume at the emulator's persistent data directory.
Start/stop operations retain the container and volume; they do not delete the
Android profile. No ADB or VNC port is published to the host by this adapter.
The adapter's tap/swipe/key/text/screenshot methods use `docker exec` to
control the emulator from inside its container. They do not connect a physical
phone to the Chromebook.

Set `MONKEY_BOT_ANDROID_IMAGE` to override the default image
(`budtmo/docker-android:emulator_14.0`). The host must have Docker, a Linux
kernel with accessible `/dev/kvm`, and enough memory and storage for the
selected number of running emulators and persistent profiles.

**Game compatibility is not verified.** The standard public Docker-Android
images are intended for emulator/testing workflows; Google Play Store support
is not listed as available in the normal images. Before using this provider
for Ant Legion, select a legally obtained image with the required Google
Mobile Services and test Google sign-in, Play Services, app installation,
graphics, and persistent login state on one disposable test instance. Do not
provision the 160-instance rotation pool until that test passes.

#### Automatic host resource reporting

The read-only host reporter at `scripts/provider_host_agent.py` can send
Docker/KVM and resource metrics to the API every 30 seconds. On the Linux
Docker/KVM host, configure these environment variables (keep the API token
private):

```bash
export MONKEY_BOT_API_URL="https://YOUR-MONKEY-BOT-SERVER"
export MONKEY_BOT_API_TOKEN="YOUR_API_BEARER_TOKEN"
export MONKEY_BOT_PROVIDER_NAME="docker-android"
export MONKEY_BOT_HOST_AGENT_INTERVAL_SECONDS=30
python3 scripts/provider_host_agent.py
```

Use the exact provider name registered by the API. For a one-time check, set
`MONKEY_BOT_HOST_AGENT_ONCE=1`. The reporter only reads host metrics and
counts containers labelled `com.monkey-bot.managed=true`; it does not create,
start, stop, or control emulators. It reports degraded when Docker, KVM, or
resource metrics cannot be verified. Protect the host and API with normal
network controls; use HTTPS for remote reporting.

Reported resource estimates are planning estimates, not safe concurrency
benchmarks. Benchmark one emulator and increase gradually before changing
provider limits.

Provider state can be refreshed without starting or deleting anything via
`POST /api/instances/provider/reconcile`. This reads each registered provider
resource and updates the saved lifecycle state. A provider reporting
`running` does not mark Android online: a fresh, verified Android runtime
heartbeat is still required. Provider inspection failures are reported per
instance and do not overwrite that instance's last saved state.

The Docker provider is an optional self-hosted runtime, not a free cloud host.
It uses the compute and storage of the Linux machine where Docker runs.


### In-app notifications and background heartbeat monitor

The authenticated notification API stores idempotent in-app alerts in the SQLite outbox. The main dashboard displays the latest 100 records, shows unread counts, and allows individual notifications to be marked read. These records are not external deliveries: no email, SMS, or push provider is configured, and pending records are not marked delivered.

The health monitor independently checks host-agent and Android-runtime heartbeat timestamps and queues an alert when either signal exceeds its stale threshold. It is observational only and never restarts an instance. It is disabled by default; enable it explicitly with:

```bash
export MONKEY_BOT_ENABLE_HEALTH_MONITOR=1
export MONKEY_BOT_HEALTH_INTERVAL_SECONDS=60
export MONKEY_BOT_HEALTH_STALE_AFTER_SECONDS=300
```

The interval must be 15–3600 seconds and the stale threshold 30–86400 seconds. Monitor status is available from the authenticated dashboard and GET /api/maintenance/health-monitor; POST /api/maintenance/health-scan performs a one-time scan. A scan only queues in-app records. Keep the feature disabled until the service is deployed with a persistent database and monitored operationally.

# Coordinator screenshot relay queue

`app/screen_relay.py` provides the durable SQLite request/result queue needed
for a remote host to return screenshots through the coordinator rather than
opening its localhost-only screen endpoint to the network.

The queue has host-scoped requests, one-time pending-to-processing claims,
short request expirations, bounded PNG payloads, dimension validation, and
host-bound result completion. Results are returned as bytes to the coordinator
caller; the module itself does not expose an HTTP route.

## Current integration status

The coordinator API now exposes:
- Admin: POST /api/runtime/screens to enqueue a request, then GET
  /api/runtime/screens/{request_id} to read its state/result.
- Host-scoped token: GET
  /api/runtime/hosts/{host_id}/screen-requests/next to claim one request.
- Host-scoped token: POST the matching /complete or /fail endpoint to return
  the capture outcome.

The remote scheduler client and host agent poll at most one request per normal
host cycle. The host refuses to capture unless the requested guest has an
acknowledged active lease owned by that worker. The launcher creates the
capture service automatically when coordinator_url is configured.

The Control Center now provides a one-time screenshot preview and a running-
nest discovery endpoint. The dashboard can list guests only when their lease is
running/unexpired and their host heartbeat is recent; selecting a guest fills
its assigned host automatically. It still does not provide continuous video.
The existing local screen endpoint remains localhost-only and unchanged.


## Dashboard preview

The Control Center now has a **Remote nest screen** panel. Enter the runtime
host ID and instance/profile ID, then request a one-time capture. The browser
polls the admin-only request status endpoint and displays the returned PNG.
The request expires after 45 seconds in this dashboard flow.

This is a still-image preview, not a live video stream. The dashboard does not
discover host/profile pairings automatically yet; the operator must know the
host ID and exact instance ID. A host that is offline, has no active lease for
that profile, or cannot reach the coordinator will not produce an image.


## Running guest discovery

Admin dashboard clients can call GET /api/runtime/active-instances. The
response includes only guests in the running state with an unexpired lease on
an enabled host whose heartbeat is within the scheduler's heartbeat timeout.
It returns instance ID, platform, host ID, remaining lease seconds, and host
heartbeat age. It intentionally excludes queued/starting/orphaned guests and
guests on stale hosts. This is discovery metadata only; it does not start,
stop, or control a guest.


## Sequential auto-refresh

The Remote nest screen panel supports **Capture once** and **Start auto-refresh**.
Auto-refresh sends one request, waits for that request to complete or expire,
then waits 12 seconds before creating the next request. It never intentionally
queues overlapping captures for the selected nest. **Stop** takes effect after
the current request finishes or times out. Changing the selected nest stops
the loop. This is periodic still-image polling, not a continuous video stream;
actual refresh speed depends on host-agent polling and screenshot capture time.


## Capture target validation

The admin screenshot-request endpoint checks the scheduler's current active
guest list before creating a relay request. The instance must have a running,
unexpired lease on the exact requested host, and that host must be enabled
with a fresh heartbeat. Stale dashboard selections are rejected with HTTP 409;
refresh running-nest discovery before trying again. This check is repeated
when each request is created, including auto-refresh requests.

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

The dashboard image viewer and a user-facing UI to create/poll requests are
still not connected. This is an API/host transport milestone, not a finished
screen-viewing experience. The existing local screen endpoint remains
localhost-only and unchanged.


## Dashboard preview

The Control Center now has a **Remote nest screen** panel. Enter the runtime
host ID and instance/profile ID, then request a one-time capture. The browser
polls the admin-only request status endpoint and displays the returned PNG.
The request expires after 45 seconds in this dashboard flow.

This is a still-image preview, not a live video stream. The dashboard does not
discover host/profile pairings automatically yet; the operator must know the
host ID and exact instance ID. A host that is offline, has no active lease for
that profile, or cannot reach the coordinator will not produce an image.

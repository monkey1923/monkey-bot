# Coordinator screenshot relay queue

`app/screen_relay.py` provides the durable SQLite request/result queue needed
for a remote host to return screenshots through the coordinator rather than
opening its localhost-only screen endpoint to the network.

The queue has host-scoped requests, one-time pending-to-processing claims,
short request expirations, bounded PNG payloads, dimension validation, and
host-bound result completion. Results are returned as bytes to the coordinator
caller; the module itself does not expose an HTTP route.

## Current integration status

This is the persistence layer only. The admin request endpoint, host-token
poll/result endpoints, remote host polling loop, and dashboard image viewer are
not connected yet. Do not treat a queued request as a completed screenshot.
The existing local screen endpoint remains localhost-only and unchanged.

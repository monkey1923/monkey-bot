# Local screen preview API

The Linux host agent can optionally expose read-only screenshots for guests whose
runtime leases are currently owned by that host.

## Enable

Set a separate high-entropy token in the host agent environment:

```sh
export MONKEY_BOT_LOCAL_SCREEN_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
```

Start the host agent normally. The optional endpoint listens on
`127.0.0.1:8765` by default. Override the port with `screen_api_port` in the
host-agent JSON configuration. The bind address is intentionally restricted to
loopback; do not expose this endpoint directly to a LAN or the public internet.

## Capture

```sh
curl -H "Authorization: Bearer $MONKEY_BOT_LOCAL_SCREEN_TOKEN" \
  http://127.0.0.1:8765/screen/INSTANCE_ID --output screen.png
```

The endpoint returns PNG bytes and capture metadata headers. Requests require
the separate local token and an acknowledged, currently active worker lease.
Screenshots are rate-limited per guest, size-limited, and sent with
`Cache-Control: no-store`. No touch, swipe, key, text, or arbitrary ADB route is
exposed by this API.

## Current limitation

This is a host-local preview endpoint, not yet a coordinator relay or dashboard
viewer. A phone or iPhone cannot reach it through the central Monkey Bot API yet.
The endpoint is disabled unless `MONKEY_BOT_LOCAL_SCREEN_TOKEN` is configured.
Collection dispatch remains disabled until live tile occupancy and incoming
march detection are implemented and verified.

# Android device control and sessions

`app/android_device.py` provides a per-profile `AndroidDeviceController` for
low-level ADB operations. It supports:

- `tap(instance_id, x, y)`
- `swipe(instance_id, x1, y1, x2, y2, duration_ms=300)`
- `keyevent(instance_id, key)` using a numeric keycode or `KEYCODE_*` name
- `text(instance_id, value)` for bounded text entry
- `screenshot(instance_id)` returning PNG bytes from `adb exec-out screencap -p`

Every operation resolves the instance's configured `emulator-<port>` serial and
uses an argument array (never a locally interpolated shell command). Coordinates
and swipe durations are validated, key names are restricted, and screenshot
output must have a PNG signature. Commands have a bounded timeout.

## Lease-guarded session facade

`app/android_session.py` wraps these primitives in an
`AndroidAutomationSession`. Create it through
`RuntimeWorker.android_session(device_controller)`. The facade checks that
the worker currently owns an acknowledged running lease before allowing input
or screenshots. Starting, queued, stopped, orphaned, or other-host guests are
rejected. When the worker releases a guest, the session automatically stops
authorizing operations for that instance.

Screenshot capture returns a `ScreenCapture` record with the instance ID,
UTC capture timestamp, PNG bytes, and dimensions parsed from the PNG IHDR.
The screenshot is not persisted automatically; callers decide whether and
where to store it.

This is still a generic control surface. It does not yet recognize Ant Legion
screens, infer button locations, manage account credentials, or decide which
action a nest should take. Screen understanding and verified game-state actions
are the next layer. Arbitrary taps must not be treated as proof that a game
action succeeded.

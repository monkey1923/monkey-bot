# Android device control primitives

`app/android_device.py` provides a per-profile `AndroidDeviceController` for the
next automation layer. It supports:

- `tap(instance_id, x, y)`
- `swipe(instance_id, x1, y1, x2, y2, duration_ms=300)`
- `keyevent(instance_id, key)` using a numeric keycode or `KEYCODE_*` name
- `text(instance_id, value)` for bounded text entry
- `screenshot(instance_id)` returning PNG bytes from `adb exec-out screencap -p`

Every operation resolves the instance's configured `emulator-<port>` serial and
uses an argument array (never a locally interpolated shell command). Coordinates
and swipe durations are validated, key names are restricted, and screenshot
output must have a PNG signature. Commands have a bounded timeout.

This is intentionally a primitive control surface. It does not yet recognize
Ant Legion screens, infer button locations, manage account credentials, or decide
which action a nest should take. Screen understanding and verified game-state
actions are the next layer; arbitrary taps should not be treated as proof that a
game action succeeded.

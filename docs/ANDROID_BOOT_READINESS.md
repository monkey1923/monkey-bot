# Android boot readiness

Monkey Bot now distinguishes emulator process creation from a usable Android guest.
The Linux adapter polls ADB for `sys.boot_completed=1` on the profile's configured
emulator serial. The runtime worker acknowledges the scheduler lease as running
only after this readiness check succeeds. A timeout is treated as a launch
failure: the adapter is stopped and the profile is returned to the queue.

## Host configuration

Each profile needs both an AVD mapping and an ADB serial mapping. For example:

```json
{
  "avd_for_instance": {"nest-01": "MonkeyBot_01"},
  "adb_serial_for_instance": {"nest-01": "emulator-5554"}
}
```

Use unique AVDs and emulator ports for concurrently running profiles. The ADB
serial must correspond to the emulator process launched for that profile. The
example serial is illustrative; do not reuse it across simultaneous guests.

The host must have `adb` installed and accessible on PATH, or `adb_path` must
point to its executable. A missing ADB binary or serial mapping fails closed;
Monkey Bot will not claim the guest is ready. Boot completion confirms Android
startup only. It does not prove the game is installed, logged in, or ready for
automation.

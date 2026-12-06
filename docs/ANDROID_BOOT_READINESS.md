# Android boot readiness

Monkey Bot distinguishes emulator process creation from a usable Android guest.
The Linux adapter exposes a single-shot ADB probe for
`sys.boot_completed=1` on the profile's configured emulator serial. The runtime
worker checks readiness on successive loop ticks rather than blocking for a
long boot timeout. While Android is booting, the worker renews the scheduler
lease and keeps the profile in the `starting` state. It acknowledges the lease
as running only after the probe succeeds.

If the ADB probe reports not-ready, the worker renews the lease and checks
again on its next tick. If the probe itself errors (for example, ADB is missing
or the serial mapping is invalid), the worker stops the guest and returns the
profile to the queue. If lease renewal fails during startup, it stops the guest
and releases the lease. This avoids the previous failure mode where a blocking
boot wait could outlast the default 90-second lease.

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

## Worker loop requirement

The host-agent loop must continue ticking while guests are in `starting` so
that the worker can renew their leases and poll readiness. Do not wrap startup
in a long blocking wait. The legacy `wait_until_booted` helper remains available
for diagnostics, but the runtime worker uses `is_booted` one probe at a time.

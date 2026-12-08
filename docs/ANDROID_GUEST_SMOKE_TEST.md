# Android guest boot smoke test

The smoke test validates one existing Android Virtual Device (AVD) on a
provisioned Linux x86_64 host. It is an opt-in local hardware test; it does not
enroll the host, contact the coordinator, create an AVD, install SDK packages,
or establish multi-instance capacity.

## Requirements

- Linux on x86_64/amd64.
- Android SDK with the Emulator and Android Debug Bridge (adb).
- One already-created AVD.
- Accessible read/write /dev/kvm.
- At least 1.5 GiB available RAM and 4 GiB free disk under the probed workspace.
- Python dependencies for Monkey Bot installed.

The host capability probe reports the actual blockers and conservative
resource estimates. Its estimated guest ceiling is a planning estimate, not a
load test or guarantee.

## 1. Inspect host readiness

From the repository root:

```bash
python scripts/probe_android_host.py --sdk-root "$ANDROID_SDK_ROOT"
```

Review the JSON report. The smoke test will refuse to start unless
runtime_ready is true. In particular, verify readiness_blockers is empty,
emulator_path and adb_path are populated, and the intended AVD appears in
avds.

If your SDK is not in ANDROID_SDK_ROOT, pass its actual path to --sdk-root.
The AVD directory defaults to ~/.android/avd; if yours is elsewhere, pass
--avd-home in the next step.

## 2. Run one disposable AVD

Use an AVD reserved for testing. The script starts the selected AVD, waits for
Android's sys.boot_completed=1 property, captures a PNG with ADB, and then
stops the test guest.

```bash
python scripts/smoke_test_android_guest.py \\
  --avd "YOUR_AVD_NAME" \\
  --output "$HOME/monkey-bot-smoke-test.png"
```

The output path must not already exist; the script refuses to overwrite it.
Optional flags:

- --port 5554: emulator console port (must be even and in 5554–65534).
- --timeout 300: boot wait timeout in seconds.
- --sdk-root /path/to/Android/Sdk: explicit SDK location.
- --avd-home /path/to/.android/avd: explicit AVD directory.

A successful JSON result includes android_booted: true, the ADB serial,
the screenshot path, and its byte size. Open the PNG to confirm the guest
display is rendered as expected.

## Safety and limitations

- Run this only when the selected AVD is idle and safe to stop. The script
deliberately shuts down the selected test guest after capture.
- It refuses to overwrite an existing screenshot.
- It uses the adapter's AVD and console-port ownership locks to avoid
overlapping another managed guest.
- A timeout, ADB failure, or invalid screenshot is reported as a failure; the
script attempts to stop the guest in its cleanup path.
- This validates one local guest only. It does not validate host enrollment,
coordinator dispatch, remote screenshot publishing, restart recovery,
concurrent guests, or the 160-active / unlimited-profile goals.
- A passing CI test validates the smoke-test logic with mocks. Only a
successful run on a real provisioned Linux/KVM host demonstrates a real
Android guest boot.

Do not use a production AVD containing work you need to preserve for this
first test. Use a disposable AVD and verify its name before running the command.

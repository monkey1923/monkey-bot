# Android branch handoff

Branch: fix/android-boot-diagnostics. Review and test before merging. This branch does not deploy a hosted emulator service.

## Integration boundaries

- AndroidEmulatorAdapter: process discovery, boot and package-service readiness, per-AVD startup logs, controlled restart.
- AndroidDeviceController and AndroidSession: checksum-checked standalone APK installation, launch, foreground and health probes, lease-guarded input and capture.
- AvdRegistry: persistent exclusive ownership; released profiles are quarantined, not automatically reusable. Pause preserves ownership.
- CharacterSelection, CharacterRotation, CharacterActivity, RotationDeadline and CharacterHandoff: configurable creation targets, selected/all characters, daily coverage, safe rotation and identity checks. No fixed 48-character product cap.
- Navigation, network, startup, resource and recovery policies are building blocks, not a fully wired execution pipeline.
- NestTaskQueue: recover interrupted dispatches only at exclusive worker startup; reconcile uncertain outcomes before further actions.

## Platform integration

Keep normal player authentication separate from internal runtime credentials. Scope every account, instance, action and screenshot to its authorized owner. Never expose a shared administrator token to players. Keep registered profile counts separate from hardware-limited concurrent guests. Use stable VPN routing during a session; actual tunnel provisioning and route enforcement remain to be implemented.

## Acceptance gates

1. CI passes all existing and new tests; inspect failures rather than bypassing assertions.
2. Boot a real independent Android guest and verify package service readiness.
3. Install a trusted compatible game build, launch it, and verify interactive screenshots.
4. Verify account identity, character switching, persistence after pause/restart and cross-account isolation.
5. Calibrate game screen recognition and action postconditions using real captures. Verify collection tile safety, training, rally modes, shields, queen progression and Showdown separately. Never automatically retry uncertain resource-consuming actions.
6. Test recovery and VPN enforcement before allowing unattended gameplay.
7. Measure host memory, disk and CPU use with incremental concurrency. No claim of 160 simultaneous guests without load testing.

Run python -m pip install -r requirements-dev.txt and python -m pytest tests -q. Unit tests do not establish real emulator or game functionality. No production deployment, merge, or player credential migration is authorized by this document.

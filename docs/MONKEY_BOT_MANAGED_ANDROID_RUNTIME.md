# Monkey Bot Managed Android Runtime

## Product decision

Monkey Bot should be the product users open and operate. BlueStacks and LDPlayer
are not required user-facing applications. Their useful product concepts are
managed Android guests, virtual-device profiles, lifecycle controls, snapshots,
resource limits, and input/screen streaming.

We must not copy, repackage, or depend on proprietary BlueStacks/LDPlayer
binaries or code. Instead, Monkey Bot owns the control plane, host agent,
instance registry, Android guest lifecycle, automation, and user interface.
For the first Linux runtime backend, use the Android Emulator/AVD technology
where its license and host requirements permit. Keep the backend behind an
adapter so a future compatible open runtime can replace it.

## User experience

- User opens Monkey Bot from Chromebook, Android, or iPhone.
- The app/web dashboard authenticates and displays the user's nest profiles.
- The control plane queues work and assigns guests to registered runtime hosts.
- A host agent starts and manages Android guests locally or on remote Linux
  machines, subject to measured CPU, RAM, disk, and virtualization capacity.
- Screens, status, logs, and permitted controls are presented through Monkey Bot.
- Users do not need to open BlueStacks or LDPlayer.

The Android and iPhone clients are control surfaces, not promises that iOS or
ordinary Android app sandboxes can host hundreds of Android virtual machines.
An Android phone may be a supported endpoint or a limited host only where the
OS, device, and permitted runtime actually support it. iPhone remains a
management client. Scaling many simultaneous guests requires appropriately
sized Linux hosts or a distributed host pool.

## Existing implementation mapping

- `app/instance_scheduler.py`: profiles, global active ceiling, host resource
  budgets, leases, and assignment.
- `app/host_agent.py` and `app/runtime_worker.py`: host-side orchestration.
- `app/android_emulator_adapter.py`: first Linux guest backend; launches
  configured AVDs and checks Android boot state.
- `app/remote_scheduler.py`: remote control-plane communication.
- `app/android_session.py`, screen observer, and verified actions: controlled
  guest interaction.
- Dashboard/API: the single user-facing product surface.

## Delivery gates

1. Keep the runtime backend replaceable; do not couple scheduling to one vendor.
2. Make one Linux host boot and stop one configured AVD reliably.
3. Verify ADB serial isolation, boot readiness, lease renewal, restart recovery,
   and clean shutdown.
4. Add a Monkey Bot screen/control stream so the user never needs a vendor UI.
5. Add the inventory, tile-collision, and march safety checks before collection
   dispatch is enabled.
6. Benchmark several guests on real hardware, then scale host pools gradually.
7. Test 500 saved profiles separately from 160 simultaneously running guests.

## Honest platform boundary

A shared Monkey Bot interface across Chromebook, Android, and iPhone is
achievable. A shared local emulator engine running natively on all three is
not a realistic assumption: iOS does not permit arbitrary Android guest
virtualization, and Android phones are highly constrained by device and OS.
The product should hide those differences behind the host/endpoint model,
not claim every phone runs the same emulator locally.

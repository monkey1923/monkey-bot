# Chromebook and emulator-host readiness check

From the Chromebook's Linux (Crostini) terminal, run:

```bash
python3 scripts/check_emulator_host.py
```

The read-only diagnostic checks whether the current Linux environment can see
Docker, a running Docker daemon, the KVM device, CPU virtualization flags,
available memory, and the home filesystem. It does not install software,
change Chromebook settings, or launch an emulator. A non-zero exit status means
one or more basic prerequisites were not detected.

ChromeOS Linux containers often do not expose nested hardware virtualization.
If the report says `/dev/kvm` is missing, this Chromebook environment cannot
currently serve as the accelerated Docker Android emulator host. The dashboard
can still be opened and operated from the Chromebook; the emulator engine
would need a compatible Linux host. Do not try to compensate by launching
hundreds of unaccelerated emulators.

The Docker Android provider also refuses to create an emulator unless at least
4 GiB of RAM is currently available and the home filesystem has at least 20 GiB
free. These are conservative minimum gates for attempting one emulator, not a
capacity estimate. A host can pass these checks and still be too small for the
game or for multiple simultaneous sessions.

A passing report is only a prerequisite screen, not proof of performance or
160-instance capacity. First provision and test one emulator, verify that the
game installs and remains stable, then test a small batch while measuring
memory, CPU, disk, thermals, and network behavior. Capacity must be measured
on the actual hardware.

## Device roles

| Device | Intended role |
| --- | --- |
| Chromebook | Main development/control device; can host the backend/emulators only if its Linux environment passes the host checks and has sufficient measured resources. |
| Android phone | Opens the same mobile dashboard. A physical Android phone can also run a separate Termux-side helper where explicitly supported, but it is not a substitute for the emulator host. |
| iPhone | Opens and installs the same dashboard as a Home Screen web app. iOS browser restrictions mean it is a control client, not a host for a 160-emulator background farm. |

The dashboard is one shared web application and database, not three separate
copies. Use the same secure HTTPS deployment from all devices.

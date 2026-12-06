# Emulator process recovery after host-agent restart

The Linux Android adapter now inspects `/proc` for an already-running emulator
with the exact configured `-avd <name>` argument. If the host agent restarts
while the guest remains alive, the next worker cycle can recognize that process
instead of launching a duplicate.

The adapter can also stop a matching process it did not create in its current
Python process. It sends SIGTERM, waits up to ten seconds, then sends SIGKILL
only if that same PID remains present.

## Important operating constraints

- Map each profile to a dedicated AVD name. Sharing one AVD name across profiles
  makes process ownership ambiguous and is not supported.
- The process check is Linux-specific and depends on readable `/proc/<pid>/cmdline`.
- This verifies that the emulator process exists; it does not prove Android has
  completed boot or that Ant Legion is ready.
- If the host itself reboots, its old emulator processes are gone. The agent
  can then safely start fresh guests after it re-registers and receives leases.
- The adapter never kills a process unless its command line identifies the
  configured emulator executable and exact AVD argument.

This is host-process recovery, not cloud failover. A remote host that cannot be
reached still requires the explicit orphan-recovery confirmation documented in
`ORPHAN_RECOVERY.md`.

# Orphaned runtime guest recovery

A profile in the `orphaned` state had reached `running`, then stopped renewing
its lease. Monkey Bot deliberately keeps that profile reserved to its former
host: a network partition or crashed coordinator does not prove that the
emulator process has stopped.

## Review and recover

1. Open the Control Center and refresh Fleet status.
2. Review the **Orphaned runtime guests** table and note the profile and former
   host.
3. Verify out-of-band that the former host is powered off or that the specific
   emulator process has been stopped. A stale heartbeat alone is not sufficient.
4. Use **Recover…** and confirm the stop only after that verification.
5. The profile returns to the queue and may be assigned to a healthy compatible
   host. The old lease token is cleared.

The recovery API is admin-token protected:

`POST /api/runtime/maintenance/orphans/{instance_id}/recover?host_id={former_host_id}&host_confirmed_stopped=true`

The scheduler checks both the `orphaned` state and the expected former host ID.
It rejects missing confirmation or a mismatched host. Do not automate this
confirmation: it is an operator attestation that duplicate execution is no
longer possible.

This process manages scheduler ownership; it does not itself verify or kill a
remote Android emulator process.

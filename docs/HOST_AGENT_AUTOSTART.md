# Host agent auto-start (Linux)

This service template runs one Monkey Bot runtime host agent under systemd and
restarts it after unexpected exits or machine reboots. It does not install the
Android SDK, create Android system images, or guarantee a particular emulator
capacity. Run the host preflight first and only enroll a machine after its
emulator and AVDs are ready.

## Install layout

The example unit assumes:

- Repository and virtual environment: `/opt/monkey-bot`
- Host configuration: `/etc/monkey-bot/host-agent.json`
- Secret environment file: `/etc/monkey-bot/host-agent.env`
- Writable runtime data: `/var/lib/monkey-bot`

Create a dedicated service account and directories, then install the unit:

```sh
sudo useradd --system --create-home --home-dir /var/lib/monkey-bot --shell /usr/sbin/nologin monkeybot
sudo usermod -aG kvm monkeybot
sudo install -d -o root -g monkeybot -m 0750 /etc/monkey-bot
sudo install -d -o monkeybot -g monkeybot -m 0750 /var/lib/monkey-bot /var/lib/monkey-bot/avd
sudo install -m 0644 deploy/systemd/monkey-bot-host-agent.service /etc/systemd/system/monkey-bot-host-agent.service
```

Copy and edit `config/host-agent.example.json` to
`/etc/monkey-bot/host-agent.json`. Set a unique `host_id`, the actual SDK
and AVD paths, and the coordinator URL when using a central API. Point
`scheduler_db` and `avd_registry_db` into `/var/lib/monkey-bot`, and set
`avd_home` to `/var/lib/monkey-bot/avd` so emulator guest data remains writable
under the service's filesystem restrictions. Ensure the service account can
read the SDK and write the configured AVD/database paths.

## Secret handling

For a remote coordinator, put the API token in the environment file, not the
JSON config or a command-line argument:

```sh
sudo install -o root -g monkeybot -m 0640 /dev/null /etc/monkey-bot/host-agent.env
sudoedit /etc/monkey-bot/host-agent.env
```

Add this line to the file:

```sh
MONKEY_BOT_API_TOKEN=replace-with-your-coordinator-token
```

The token currently has the same API permissions as the coordinator admin
token. Use a dedicated token for each trusted host only if your deployment
process supports rotation and revocation; do not distribute an admin token to
machines you do not control. Lease tokens are sent in request headers rather
than URL query strings.

## Validate and enable

Run the host preflight as the service account before enabling auto-start:

```sh
sudo -u monkeybot /opt/monkey-bot/.venv/bin/python /opt/monkey-bot/scripts/run_host_agent.py --config /etc/monkey-bot/host-agent.json --check
```

Then enable and inspect the service:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now monkey-bot-host-agent.service
systemctl status monkey-bot-host-agent.service
journalctl -u monkey-bot-host-agent.service -f
```

The agent refreshes capacity, heartbeats the coordinator, renews running guest
leases, and claims work. It backs off after coordinator errors. On a clean
service stop it attempts to stop its tracked guests and release their leases.

## Important limits

- This unit is for Linux hosts that can run the Android Emulator and access
  KVM. It is not an iPhone emulator or an iOS background service.
- Android phones and iPhones can still be management clients; they do not
  become 500-instance emulator hosts by installing this service.
- The scheduler supports 500 registered profiles and a 160-active global
  ceiling, but actual guest count is bounded by measured host resources,
  available AVDs, and the coordinator's shared scheduler state.
- The current remote-host API still uses the global API bearer token. Scoped
  per-host credentials and self-service enrollment are not implemented yet.

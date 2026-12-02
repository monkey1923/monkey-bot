# Hosting Monkey Bot

Monkey Bot can run as a container on any Linux VM with Docker or a compatible container runtime. The container image is architecture-neutral for the Python application and can be built for ARM64 or AMD64.

## What this deployment runs

This deploys the **control plane**: FastAPI, the browser dashboard, account/instance registry, activity records, and (when the rotation-queue branch is included) persistent task planning and reservation APIs.

It does **not** provision Android devices, start or stop Android instances, run game automation, or provide 10–20 Android emulator slots. Those require a separate supported Android host/provider and a tested worker adapter. Do not treat a healthy API container as proof that any Android instance is online.

## Requirements

- Linux VM with Docker Engine and Docker Compose plugin (or another OCI-compatible runtime)
- At least 1 GB RAM for the control plane; 2 GB or more is preferable
- Persistent disk mounted at `/data`
- HTTPS reverse proxy or managed TLS in front of port 8000
- A long random `MONKEY_BOT_API_TOKEN`

## Quick start

From the repository root:

```bash
docker build -t monkey-bot:latest .
mkdir -p data
export MONKEY_BOT_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
docker run -d --name monkey-bot --restart unless-stopped \
  -p 127.0.0.1:8000:8000 \
  -v "$PWD/data:/data" \
  -e MONKEY_BOT_API_TOKEN \
  -e MONKEY_BOT_DB=/data/monkey-bot.sqlite3 \
  monkey-bot:latest
```

The dashboard is available locally at `http://127.0.0.1:8000/`. Keep the service bound to loopback until HTTPS and firewall rules are configured. Do not expose port 8000 directly to the public internet.

## Compose example

```yaml
services:
  monkey-bot:
    build: .
    container_name: monkey-bot
    restart: unless-stopped
    ports:
      - "127.0.0.1:8000:8000"
    environment:
      MONKEY_BOT_API_TOKEN: ${MONKEY_BOT_API_TOKEN:?Set a strong API token}
      MONKEY_BOT_DB: /data/monkey-bot.sqlite3
    volumes:
      - ./data:/data
```

Create a local `.env` file with a generated token before running Compose. Keep `.env` out of version control and restrict its file permissions.

## Oracle Cloud Always Free as a control-plane host

Oracle currently documents Always Free Ampere A1 allowance equivalent to up to 2 OCPUs and 12 GB RAM per tenancy, subject to monthly OCPU-hour and memory-hour quotas and regional capacity. This is suitable to evaluate for the **control plane**, not for hosting 10–20 full Android emulators. A1 is ARM64; the Dockerfile supports ARM64-compatible Python dependencies.

Oracle requires payment-card information for identity verification, may place a temporary authorization hold, and free capacity is not guaranteed in every region. Do not upgrade to Pay As You Go or create paid resources unless you deliberately choose to. Set budget alerts and verify each resource is marked Always Free before creating it. Oracle's current documentation: https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm

## Google Cloud alternative

Google's Always Free Compute Engine allowance is one non-preemptible e2-micro VM in eligible US regions, with 30 GB-months standard disk and 1 GB/month outbound transfer. It is much smaller than the Oracle A1 option and is only a candidate for a very light API/control-plane test. A billing account is required; review network and disk charges before creating resources. Official details: https://docs.cloud.google.com/free/docs/free-cloud-features

## Persistence and security

- Keep `/data` on persistent storage. The SQLite database must not live only in the container's writable layer.
- Back up the database before upgrades and test restore procedures.
- Set a unique random API token through the host's secret/environment facility. Never commit it or include it in logs.
- Use HTTPS, firewall restrictions, and restricted SSH access.
- Current heartbeat installer credential files are restricted by OS permissions but are not application-level encrypted. Treat those agents as prototypes until encrypted secret handling is implemented.
- Do not store game passwords, email passwords, recovery codes, verification codes, or VPN credentials in account records or notes.

## Android execution is a separate phase

The VM running this container is not automatically an Android emulator host. The target of 10–20 concurrently active instances requires separate capacity planning, a provider that supports Android/KVM or physical Android devices, and a worker adapter with verified lifecycle control. Keep the queue in planning/reservation mode until that provider is selected and tested.

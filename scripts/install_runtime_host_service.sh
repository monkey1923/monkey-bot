#!/usr/bin/env bash
# Install the Android runtime host agent as a hardened systemd service.
set -Eeuo pipefail

SERVICE_NAME="monkey-bot-runtime-host"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
CONFIG_PATH="${REPO_DIR}/config/host-agent.example.json"
PYTHON_BIN=""

usage() {
  cat <<'EOF'
Usage: sudo bash scripts/install_runtime_host_service.sh [--config PATH] [--python PATH]

Installs and enables a system-level systemd unit for scripts/run_host_agent.py.
The host configuration and enrollment token must already exist.
EOF
}

while (($#)); do
  case "$1" in
    --config) [[ $# -ge 2 ]] || { usage >&2; exit 2; }; CONFIG_PATH="$2"; shift 2 ;;
    --python) [[ $# -ge 2 ]] || { usage >&2; exit 2; }; PYTHON_BIN="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run with sudo: sudo bash scripts/install_runtime_host_service.sh" >&2
  exit 2
fi
if ! command -v systemctl >/dev/null 2>&1 || ! systemctl is-system-running >/dev/null 2>&1; then
  echo "A running systemd system manager is required." >&2
  exit 2
fi
if [[ ! -f "$CONFIG_PATH" ]]; then
  echo "Host config not found: $CONFIG_PATH" >&2
  exit 2
fi
if [[ "$REPO_DIR" =~ [[:space:]] || "$CONFIG_PATH" =~ [[:space:]] ]]; then
  echo "Repository and config paths containing whitespace are not supported by this installer." >&2
  exit 2
fi

SERVICE_USER="${SUDO_USER:-root}"
if [[ "$SERVICE_USER" == "root" ]]; then
  echo "Refusing to run the Android host agent as root. Invoke this script with sudo from the host user's account." >&2
  exit 2
fi
SERVICE_GROUP="$(id -gn "$SERVICE_USER")"
SERVICE_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
[[ -n "$SERVICE_HOME" && -d "$SERVICE_HOME" ]] || { echo "Could not resolve home for $SERVICE_USER" >&2; exit 2; }

if [[ -z "$PYTHON_BIN" ]]; then
  if [[ -x "$REPO_DIR/.venv/bin/python" ]]; then
    PYTHON_BIN="$REPO_DIR/.venv/bin/python"
  else
    PYTHON_BIN="$(command -v python3 || true)"
  fi
fi
[[ -n "$PYTHON_BIN" && -x "$PYTHON_BIN" ]] || { echo "Python executable not found." >&2; exit 2; }
"$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' || {
  echo "Python 3.10 or newer is required." >&2; exit 2;
}

TOKEN_FILE="${SERVICE_HOME}/.config/monkey-bot/host-token.env"
if [[ -f "$TOKEN_FILE" ]]; then
  chmod 600 "$TOKEN_FILE"
  chown "$SERVICE_USER:$SERVICE_GROUP" "$TOKEN_FILE"
fi

UNIT_PATH="/etc/systemd/system/${SERVICE_NAME}.service"
TMP_UNIT="$(mktemp)"
trap 'rm -f "$TMP_UNIT"' EXIT
cat >"$TMP_UNIT" <<EOF
[Unit]
Description=Monkey Bot Android Runtime Host Agent
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=300
StartLimitBurst=10

[Service]
Type=simple
User=$SERVICE_USER
Group=$SERVICE_GROUP
WorkingDirectory=$REPO_DIR
Environment=PYTHONUNBUFFERED=1
Environment=MONKEY_BOT_HOST_TOKEN_FILE=$TOKEN_FILE
ExecStart=$PYTHON_BIN $REPO_DIR/scripts/run_host_agent.py --config $CONFIG_PATH
Restart=on-failure
RestartSec=10
TimeoutStopSec=45
KillSignal=SIGTERM
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectKernelTunables=true
ProtectKernelModules=true
ProtectControlGroups=true
LockPersonality=true
RestrictSUIDSGID=true
UMask=0077

[Install]
WantedBy=multi-user.target
EOF

install -o root -g root -m 0644 "$TMP_UNIT" "$UNIT_PATH"
systemctl daemon-reload
systemctl enable --now "$SERVICE_NAME"
echo "Installed and started $SERVICE_NAME."
echo "Check status: sudo systemctl status $SERVICE_NAME"
echo "Follow logs:  sudo journalctl -u $SERVICE_NAME -f"
echo "Edit config:  $CONFIG_PATH"
echo "Token file:   $TOKEN_FILE"
echo "The service runs as $SERVICE_USER, not root. Android SDK/AVD files must be readable and writable by that user."

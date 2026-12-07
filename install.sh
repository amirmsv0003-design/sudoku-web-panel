#!/usr/bin/env bash
# sudoku-web-panel installer — installs the Flask panel as a systemd/OpenRC service.
# Run as root:  sudo bash install.sh
set -euo pipefail

PANEL_PORT="${PANEL_PORT:-8443}"
PANEL_DOMAIN="${PANEL_DOMAIN:-}"
PANEL_LANG="${PANEL_LANG:-fa}"
PANEL_USERNAME="${PANEL_USERNAME:-admin}"
PANEL_PASSWORD="${PANEL_PASSWORD:-}"
INSTALL_DIR="${INSTALL_DIR:-/opt/sudoku-web-panel}"
SERVICE_NAME="sudoku-web-panel"

say()  { printf '\033[1;32m[+]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[!]\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[x]\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run this installer as root (sudo bash install.sh)"

# ── locate the panel sources (next to this script, or $PWD) ────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$SCRIPT_DIR"
[ -f "$SRC/app.py" ] || SRC="$PWD"
[ -f "$SRC/app.py" ] || die "app.py not found next to this script"

# ── dependencies ───────────────────────────────────────────────────────────
PYTHON=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      PYTHON="$candidate"
      break
    fi
  fi
done
[ -n "$PYTHON" ] || die "python3 >= 3.10 is required"

command -v openssl >/dev/null 2>&1 || warn "openssl not found — TLS cert generation will fail until it is installed"

say "installing panel to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR"
cp -a "$SRC/." "$INSTALL_DIR/"
rm -rf "$INSTALL_DIR/.git" "$INSTALL_DIR/.state" "$INSTALL_DIR/.venv"

# ── Python runtime (venv, so we never touch system packages) ───────────────
VENV_DIR="$INSTALL_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python"
PY_RUN=""

install_python_helpers() {
  say "installing Python support packages (python3-venv / python3-pip)"
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq >/dev/null 2>&1 || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv python3-pip >/dev/null 2>&1 || true
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y python3-pip >/dev/null 2>&1 || true
  elif command -v yum >/dev/null 2>&1; then
    yum install -y python3-pip >/dev/null 2>&1 || true
  elif command -v apk >/dev/null 2>&1; then
    apk add --no-cache py3-pip >/dev/null 2>&1 || true
  elif command -v pacman >/dev/null 2>&1; then
    pacman -Sy --noconfirm python-pip >/dev/null 2>&1 || true
  elif command -v zypper >/dev/null 2>&1; then
    zypper -n install python3-pip >/dev/null 2>&1 || true
  fi
}

create_venv() {
  rm -rf "$VENV_DIR"
  "$PYTHON" -m venv "$VENV_DIR" >/dev/null 2>&1
}

say "creating a Python virtualenv at $VENV_DIR"
if ! create_venv; then
  # The venv module is a separate package on Debian/Ubuntu.
  install_python_helpers
  create_venv || true
fi

if [ -x "$VENV_PY" ]; then
  PY_RUN="$VENV_PY"
  say "installing Flask (venv)"
  "$PY_RUN" -m pip install --quiet --disable-pip-version-check --upgrade pip >/dev/null 2>&1 || true
  "$PY_RUN" -m pip install --quiet --disable-pip-version-check -r "$INSTALL_DIR/requirements.txt" >/dev/null \
    || die "could not install Flask; run manually: $PY_RUN -m pip install -r $INSTALL_DIR/requirements.txt"
else
  warn "could not create a virtualenv — falling back to a system-wide install"
  "$PYTHON" -m ensurepip --upgrade >/dev/null 2>&1 || true
  if "$PYTHON" -m pip install --quiet --disable-pip-version-check --break-system-packages \
       -r "$INSTALL_DIR/requirements.txt" >/dev/null 2>&1; then
    PY_RUN="$PYTHON"
    warn "Flask installed system-wide; installing python3-venv is recommended"
  else
    die "could not install Flask. Install the venv module and retry:
  apt-get update && apt-get install -y python3-venv python3-pip"
  fi
fi

# ── env file ───────────────────────────────────────────────────────────────
ENV_FILE="/etc/default/$SERVICE_NAME"
mkdir -p /etc/default
cat > "$ENV_FILE" <<EOF
PANEL_PORT=$PANEL_PORT
PANEL_DOMAIN=$PANEL_DOMAIN
PANEL_LANG=$PANEL_LANG
PANEL_USERNAME=$PANEL_USERNAME
PANEL_PASSWORD=$PANEL_PASSWORD
EOF
chmod 600 "$ENV_FILE"

# ── service unit ───────────────────────────────────────────────────────────
if [ -d /run/systemd/system ]; then
  UNIT="/etc/systemd/system/$SERVICE_NAME.service"
  cat > "$UNIT" <<EOF
[Unit]
Description=Sudoku web panel
After=network.target sudoku.service

[Service]
Type=simple
EnvironmentFile=-$ENV_FILE
WorkingDirectory=$INSTALL_DIR
ExecStart=$PY_RUN $INSTALL_DIR/app.py run
Restart=on-failure
RestartSec=3
# hardening
NoNewPrivileges=true
ProtectSystem=full
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/etc/sudoku /var/log /run

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now "$SERVICE_NAME"
  say "service enabled: $SERVICE_NAME (systemd)"
elif command -v rc-update >/dev/null 2>&1; then
  INITD="/etc/init.d/$SERVICE_NAME"
  cat > "$INITD" <<EOF
#!/sbin/openrc-run
name="$SERVICE_NAME"
description="Sudoku web panel"
command="$PY_RUN"
command_args="$INSTALL_DIR/app.py run"
command_background=true
pidfile="/run/$SERVICE_NAME.pid"
export PANEL_PORT="$PANEL_PORT"
export PANEL_DOMAIN="$PANEL_DOMAIN"
export PANEL_LANG="$PANEL_LANG"
export PANEL_USERNAME="$PANEL_USERNAME"
export PANEL_PASSWORD="$PANEL_PASSWORD"

depend() {
  need net
  after firewall
}
EOF
  chmod 755 "$INITD"
  rc-update add "$SERVICE_NAME" default
  rc-service "$SERVICE_NAME" start
  say "service enabled: $SERVICE_NAME (OpenRC)"
else
  warn "no systemd/openrc found — start manually: cd $INSTALL_DIR && $PY_RUN app.py run"
fi

# ── firewall (best effort) ─────────────────────────────────────────────────
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow "$PANEL_PORT/tcp" >/dev/null 2>&1 || true
  say "ufw: allowed $PANEL_PORT/tcp"
elif command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active --quiet firewalld 2>/dev/null; then
  firewall-cmd --permanent --add-port="$PANEL_PORT/tcp" >/dev/null 2>&1 || true
  firewall-cmd --reload >/dev/null 2>&1 || true
  say "firewalld: opened $PANEL_PORT/tcp"
fi

# ── done ───────────────────────────────────────────────────────────────────
HOST="${PANEL_DOMAIN:-$(hostname -I 2>/dev/null | awk '{print $1}')}"
[ -n "$HOST" ] || HOST="SERVER_IP"

say "panel installed."
echo "    url:      https://$HOST:$PANEL_PORT/"
echo "    username: $PANEL_USERNAME"
if [ -n "$PANEL_PASSWORD" ]; then
  echo "    password: (the one you set in PANEL_PASSWORD)"
else
  CREDS="/etc/sudoku/web-panel/initial-credentials.txt"
  [ -f "$CREDS" ] || CREDS="$INSTALL_DIR/.state/initial-credentials.txt"
  echo "    password: (auto-generated — see $CREDS, or set with:"
  echo "              $PY_RUN $INSTALL_DIR/app.py set-password))"
fi
echo "    logs:     journalctl -u $SERVICE_NAME -f   (or: tail -f /var/log/$SERVICE_NAME.log)"
echo "    uninstall: systemctl disable --now $SERVICE_NAME && rm -rf $INSTALL_DIR $UNIT"

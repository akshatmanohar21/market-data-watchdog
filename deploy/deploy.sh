#!/usr/bin/env bash
# Usage: deploy/deploy.sh <server-ip> <path-to-key.pem>
# Copies the project to the box and (re)starts it under systemd on port 8078.
# It never touches port 8000 or any other project's containers.
set -euo pipefail
HOST="${1:?server ip}"; KEY="${2:?path to .pem}"
DIR=market-data-watchdog
[ -f "$KEY" ] || { echo "key file not found: $KEY" >&2; exit 1; }
# the key path may contain spaces or parentheses, so never leave it unquoted
SSH_OPTS=(-i "$KEY" -o StrictHostKeyChecking=accept-new)
SSH() { ssh "${SSH_OPTS[@]}" "ubuntu@$HOST" "$@"; }
RSYNC_SSH="ssh -i $(printf '%q' "$KEY") -o StrictHostKeyChecking=accept-new"

rsync -av --exclude .git --exclude .venv --exclude .env --exclude 'data/live_*' --exclude __pycache__ \
  --exclude '/*.html' --exclude '/*_files' -e "$RSYNC_SSH" ./ "ubuntu@$HOST:$DIR/"

SSH bash -s <<REMOTE
set -euo pipefail
cd ~/$DIR
command -v docker >/dev/null || { sudo apt-get update && sudo apt-get install -y docker.io docker-compose-v2; sudo usermod -aG docker ubuntu; }
dpkg -s python3-venv >/dev/null 2>&1 || sudo apt-get install -y python3-venv
[ -f .env ] || cp .env.example .env
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
sudo cp deploy/watchdog-db.service deploy/watchdog-app.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now watchdog-db
sudo systemctl enable watchdog-app
sudo systemctl restart watchdog-app
REMOTE

echo "waiting for the app to come up (first start may record 95 s if data/ is empty) ..."
healthy=0
for i in $(seq 1 40); do
  if SSH "curl -fs http://127.0.0.1:8078/health"; then healthy=1; break; fi
  sleep 5
done
if [ "$healthy" != 1 ]; then
  echo; echo "FAILED: the app did not answer /health within ~3 minutes. On the box: journalctl -u watchdog-app -n 50" >&2
  exit 1
fi
echo; echo "other demo on 8000 still answers:"; SSH "curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/ || true"
echo "Review (Accept/Reject) needs a token: open a run page on 8078 and press 'Generate review token'. Nothing to read on the box."
echo "Now open 8078 (only) in the Lightsail console: Networking > IPv4 Firewall. Keep 5432 and 5433 closed."
echo "Then check:  curl http://$HOST:8078/health"

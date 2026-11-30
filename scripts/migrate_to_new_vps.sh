#!/usr/bin/env bash
set -euo pipefail

# One-click migration script: provisions a brand-new Ubuntu/Debian VPS from your local backup
# Usage:
#   bash scripts/migrate_to_new_vps.sh root@<NEW_VPS_IP> [BACKUP_DIR]
#
# Example:
#   bash scripts/migrate_to_new_vps.sh root@123.45.67.89

if [ $# -lt 1 ]; then
  echo "Usage: bash $0 <user@NEW_VPS_IP> [BACKUP_DIR]"
  exit 1
fi

TARGET="$1"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKUP_DIR="${2:-$ROOT_DIR/vps-backup/upcloud-2026-12-01}"

if [ ! -f "$BACKUP_DIR/capstone.env" ] || [ ! -f "$BACKUP_DIR/Caddyfile" ]; then
  echo "Error: Backup files not found in $BACKUP_DIR"
  exit 1
fi

echo "=== [1/5] Installing Docker, Caddy, Swap (2GB), and UFW on $TARGET ==="
ssh "$TARGET" 'bash -s' <<'REMOTE'
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

apt-get update -y
apt-get install -y curl git ca-certificates gnupg debian-keyring debian-archive-keyring apt-transport-https ufw docker.io docker-compose-v2

if ! command -v caddy >/dev/null 2>&1; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | tee /etc/apt/sources.list.d/caddy-stable.list >/dev/null
  apt-get update -y
  apt-get install -y caddy
fi

systemctl enable --now docker caddy

ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 8000/tcp
ufw --force enable || true

if [ -d /root/capstone/.git ]; then
  cd /root/capstone && git fetch origin main && git reset --hard origin/main
else
  git clone https://github.com/23041450154/smart-road-monitoring.git /root/capstone
fi
mkdir -p /root/.ssh /etc/caddy
chmod 700 /root/.ssh
REMOTE

echo "=== [2/5] Restoring .env, Caddyfile, and SSH authorized_keys ==="
scp "$BACKUP_DIR/capstone.env" "$TARGET:/root/capstone/.env"
scp "$BACKUP_DIR/Caddyfile" "$TARGET:/etc/caddy/Caddyfile"
if [ -f "$BACKUP_DIR/authorized_keys" ]; then
  scp "$BACKUP_DIR/authorized_keys" "$TARGET:/tmp/restored_authorized_keys"
  ssh "$TARGET" "touch /root/.ssh/authorized_keys && cat /tmp/restored_authorized_keys >> /root/.ssh/authorized_keys && sort -u /root/.ssh/authorized_keys -o /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys && rm -f /tmp/restored_authorized_keys"
fi

echo "=== [3/5] Uploading YOLO11s & YOLO11n OpenVINO models from local repo ==="
for item in yolo11n.pt yolo11s.pt yolo11n_openvino_model yolo11s_openvino_model; do
  if [ -e "$ROOT_DIR/$item" ]; then
    scp -r "$ROOT_DIR/$item" "$TARGET:/root/capstone/"
  fi
done

echo "=== [4/5] Building & starting Docker containers + reloading Caddy ==="
ssh "$TARGET" 'bash -s' <<'REMOTE'
set -euo pipefail
cd /root/capstone
docker compose -f docker-compose.prod.yml up --build -d --remove-orphans
systemctl reload caddy || systemctl restart caddy
sleep 5
docker compose -f docker-compose.prod.yml ps
curl -sS http://127.0.0.1:8000/health && echo ""
REMOTE

echo "=== [5/5] DONE! Remaining 2 manual steps ==="
echo "1. Cloudflare DNS: Update A record 'api.lajusmart.app' -> NEW_VPS_IP (DNS only / gray cloud)"
echo "2. GitHub Repo Secrets: Update 'SSH_HOST' -> NEW_VPS_IP (Settings -> Secrets and variables -> Actions)"

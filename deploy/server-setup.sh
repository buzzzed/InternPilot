#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 server for InternPilot. Run as root:
#   ssh root@SERVER 'bash -s' < deploy/server-setup.sh DOMAIN
# Safe to run again. Installs Docker, a firewall (SSH, HTTP, HTTPS only), automatic security updates, swap,
# key-only SSH, the /srv/internpilot layout, the nightly encrypted backup and a restricted deploy account.
set -euo pipefail

DOMAIN="${1:?usage: server-setup.sh DOMAIN (for example 203-0-113-5.sslip.io)}"
ROOT=/srv/internpilot
export DEBIAN_FRONTEND=noninteractive

echo "== packages"
apt-get update -q
apt-get upgrade -yq
apt-get install -yq docker.io docker-compose-v2 sqlite3 gnupg ufw unattended-upgrades fail2ban curl ca-certificates
systemctl enable --now docker

echo "== automatic security updates"
cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF

echo "== firewall: SSH, HTTP, HTTPS"
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 443/udp >/dev/null
ufw --force enable >/dev/null
# Docker publishes ports through its own iptables chain, bypassing ufw: only Caddy publishes any (80/443).

echo "== SSH: keys only"
mkdir -p /etc/ssh/sshd_config.d
# sshd keeps the FIRST value it reads, and cloud images ship 50-cloud-init.conf with passwords on: sort before it.
rm -f /etc/ssh/sshd_config.d/50-internpilot.conf
cat >/etc/ssh/sshd_config.d/01-internpilot.conf <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
systemctl reload ssh || systemctl reload sshd || true
if /usr/sbin/sshd -T | grep -qi '^passwordauthentication yes'; then
  echo "SSH still accepts passwords: check /etc/ssh/sshd_config.d" >&2; exit 1
fi
systemctl enable --now fail2ban

echo "== swap (2 GB): headroom for browser peaks"
if ! swapon --show | grep -q /swapfile; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi
sysctl -qw vm.swappiness=10
echo 'vm.swappiness=10' >/etc/sysctl.d/90-internpilot.conf

echo "== layout"
mkdir -p "$ROOT"/{data,backups,bin,src}
chmod 700 "$ROOT" "$ROOT/backups"
chown 10001:10001 "$ROOT/data"       # the container's user
chmod 700 "$ROOT/data"
if [ ! -f "$ROOT/.env" ]; then
  KEY=$(python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')
  umask 077
  cat >"$ROOT/.env" <<EOF
INTERNPILOT_DOMAIN=$DOMAIN
INTERNPILOT_PUBLIC_URL=https://$DOMAIN
INTERNPILOT_SECRET_KEY=$KEY
INTERNPILOT_TAG=none
EOF
fi
chmod 600 "$ROOT/.env"
if [ ! -f "$ROOT/.backup_key" ]; then
  (umask 077; head -c 48 /dev/urandom | base64 >"$ROOT/.backup_key")
fi

echo "== deploy account (CI): may only run deploy-ssh"
id deploy >/dev/null 2>&1 || useradd --create-home --shell /bin/bash deploy
mkdir -p /home/deploy/.ssh && chmod 700 /home/deploy/.ssh && touch /home/deploy/.ssh/authorized_keys
chmod 600 /home/deploy/.ssh/authorized_keys && chown -R deploy:deploy /home/deploy/.ssh
echo "deploy ALL=(root) NOPASSWD: $ROOT/bin/deploy.sh" >/etc/sudoers.d/internpilot-deploy
chmod 440 /etc/sudoers.d/internpilot-deploy

echo "== nightly encrypted backup (03:30) and weekly image cleanup"
cat >/etc/cron.d/internpilot <<EOF
30 3 * * * root $ROOT/bin/backup.sh nightly >>/var/log/internpilot-backup.log 2>&1
0 5 * * 0 root docker image prune -f --filter "until=336h" >/dev/null 2>&1
EOF

echo "Server ready for $DOMAIN. Next: copy deploy/ to $ROOT/bin and run deploy.sh."

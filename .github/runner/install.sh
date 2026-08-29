#!/usr/bin/env bash
# One-time setup of a self-hosted GitHub Actions runner on the VPS.
# Usage: sudo ./install.sh <registration-token>
# Token: repo Settings -> Actions -> Runners -> New self-hosted runner (valid 1h).
set -euo pipefail

TOKEN="${1:?registration token required}"
REPO_URL="https://github.com/lkstrp/pypsa-app-private"
RUNNER_USER=runner
RUNNER_HOME=/opt/actions-runner

id -u "$RUNNER_USER" &>/dev/null || useradd -r -m -d "$RUNNER_HOME" -G docker -s /bin/bash "$RUNNER_USER"
mkdir -p "$RUNNER_HOME"

VERSION=$(curl -fsSL https://api.github.com/repos/actions/runner/releases/latest | grep -oP '"tag_name": "v\K[^"]+')
curl -fsSL "https://github.com/actions/runner/releases/download/v${VERSION}/actions-runner-linux-x64-${VERSION}.tar.gz" \
  | tar -xz -C "$RUNNER_HOME"
chown -R "$RUNNER_USER:$RUNNER_USER" "$RUNNER_HOME"

apt-get install -y -qq libicu-dev unzip gpg >/dev/null
(cd "$RUNNER_HOME" && sudo -u "$RUNNER_USER" ./config.sh --unattended \
  --url "$REPO_URL" --token "$TOKEN" --name "$(hostname)" --labels self-hosted,linux,x64 --replace)

# svc.sh writes the unit, then cap memory so a runaway job is the OOM victim, not the app stack.
(cd "$RUNNER_HOME" && ./svc.sh install "$RUNNER_USER")
UNIT=$(systemctl list-unit-files 'actions.runner.*' --no-legend | awk '{print $1}' | head -1)
mkdir -p "/etc/systemd/system/${UNIT}.d"
printf '[Service]\nMemoryMax=4G\n' > "/etc/systemd/system/${UNIT}.d/override.conf"
systemctl daemon-reload
(cd "$RUNNER_HOME" && ./svc.sh start)

# Weekly cleanup of images/containers left behind by jobs (running containers are never touched).
echo "0 4 * * 0 docker system prune -af --filter until=168h" | crontab -u "$RUNNER_USER" -

systemctl status "$UNIT" --no-pager

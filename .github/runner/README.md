# Self-hosted CI runner

One runner on the `pypsa-app` VPS runs `test.yaml` for `lkstrp/pypsa-app-private`.
Jobs pick it via `runs-on: ${{ vars.CI_RUNNER || 'ubuntu-latest' }}`; the repo
variable `CI_RUNNER=self-hosted` is the switch. Delete the variable to fall back
to GitHub-hosted runners.

## Install

1. Repo Settings → Actions → Runners → New self-hosted runner, copy the token.
2. `scp .github/runner/install.sh pypsa-app:~/ && ssh pypsa-app sudo ./install.sh <token>`

Installs to `/opt/actions-runner` as user `runner` (docker group, no sudo), systemd
service with `MemoryMax=4G`, weekly `docker system prune` cron.

## Operate

```bash
ssh pypsa-app
systemctl status 'actions.runner.*'
journalctl -u 'actions.runner.*' -f
cd /opt/actions-runner && sudo ./svc.sh stop|start
```

Remove: `sudo ./svc.sh uninstall && sudo -u runner ./config.sh remove --token <token>`.

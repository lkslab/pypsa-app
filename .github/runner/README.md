# Self-hosted CI runner

`lkslab/pypsa-app` has one self-hosted runner, on the `pypsa-app` VPS. No workflow
targets it today: checks and release run on GitHub-hosted runners. A job opts in with
`runs-on: self-hosted`.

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

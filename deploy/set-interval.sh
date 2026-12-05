#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo 'Нужен root' >&2; exit 1; }
hours=$(sed -n 's/^INTERVAL_HOURS=//p' /opt/autopost/.env | tail -1)
[[ "$hours" =~ ^[1-9][0-9]*$ ]] && (( hours <= 720 )) || { echo 'INTERVAL_HOURS должно быть целым числом 1–720' >&2; exit 1; }
# RandomizedDelaySec is positive, so subtract 10 minutes for ±10 around the target.
minutes=$((hours*60-10))
mkdir -p /etc/systemd/system/autopost.timer.d
cat > /etc/systemd/system/autopost.timer.d/interval.conf <<EOT
[Timer]
OnBootSec=
OnUnitActiveSec=
OnBootSec=${minutes}min
OnUnitActiveSec=${minutes}min
RandomizedDelaySec=20min
EOT
systemctl daemon-reload
if systemctl is-active --quiet autopost.timer; then systemctl restart autopost.timer; fi

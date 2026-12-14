#!/usr/bin/env bash
set -euo pipefail

source_config="$(dirname -- "${BASH_SOURCE[0]}")/nginx-https.conf"
active_config=/etc/nginx/sites-available/trendradar-https

if sudo -n cmp -s "$source_config" "$active_config"; then
    exit 0
fi

test "$(curl -sS --max-time 5 -H 'Host: 127.0.0.1:8765' -o /dev/null -w '%{http_code}' \
    http://127.0.0.1:18765/__login_ready)" = 204
backup=$(mktemp)
trap 'rm -f "$backup"' EXIT
sudo -n cp -- "$active_config" "$backup"
sudo -n install -m 0644 "$source_config" "$active_config"

if ! sudo -n nginx -t || ! sudo -n systemctl reload nginx; then
    sudo -n install -m 0644 "$backup" "$active_config"
    sudo -n nginx -t
    sudo -n systemctl reload nginx
    exit 1
fi

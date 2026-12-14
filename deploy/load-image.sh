#!/usr/bin/env bash
set -euo pipefail

IFS= read -r checksum
IFS= read -r url
[[ "$checksum" =~ ^[0-9a-f]{64}$ ]]
[[ "$url" =~ ^https://[a-z0-9-]+\.cos\.ap-shanghai\.myqcloud\.com/trendradar/releases/[^\"[:space:]]+$ ]]

archive=$(mktemp "$(dirname -- "${BASH_SOURCE[0]}")/.image.XXXXXX")
trap 'rm -f "$archive"' EXIT
printf 'url = "%s"\n' "$url" | curl --config - --fail --silent --show-error \
    --retry 3 --connect-timeout 15 --max-time 900 --output "$archive"
printf '%s  %s\n' "$checksum" "$archive" | sha256sum -c -
sudo -n docker image load --input "$archive"

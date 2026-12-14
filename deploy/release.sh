#!/usr/bin/env bash
set -euo pipefail

revision=${1:?pass the Git commit SHA}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
cd "$(dirname -- "${BASH_SOURCE[0]}")/../.."
exec 9>.deploy.lock
flock 9

compose() {
    local release=$1
    shift
    sudo -n docker compose --project-name trendradar-radar \
        --env-file "releases/$release/image.env" --file "releases/$release/compose.yml" "$@"
}

previous=""
if [[ -f current ]]; then
    read -r previous < current
    [[ "$previous" =~ ^[0-9a-f]{40}$ ]]
fi

printf 'TRENDRADAR_IMAGE=trendradar:%s\n' "$revision" > "releases/$revision/image.env"
compose "$revision" config --quiet
printf '%s\n' "$revision" > current.tmp
if compose "$revision" up --detach --wait --wait-timeout 90; then
    mv -f current.tmp current
    exit 0
fi

rm -f current.tmp
compose "$revision" logs --tail 60 >&2 || true
if [[ -n "$previous" && "$previous" != "$revision" ]]; then
    echo "恢复上一次发布 $previous" >&2
    compose "$previous" up --detach --wait --wait-timeout 90
elif [[ -z "$previous" ]]; then
    compose "$revision" down
fi
exit 1

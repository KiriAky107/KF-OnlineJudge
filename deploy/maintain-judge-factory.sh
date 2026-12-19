#!/usr/bin/env bash
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C

factory=/var/lib/kf-judge/factory
socket=$factory/control.sock
pending=$factory/maintenance-pending
runtime=/etc/kf-judge/runtime.json
bin=/opt/kf-judge/bin

# Allow an install or a previous maintenance run to finish first.
exec 9>/etc/kf-judge/.install.lock
flock -n 9 || exit 0

# From the installed 4096-request factory and one worker slot (up to
# 2 compilation helpers + 2 helpers per case, 256 cases). Keep two jobs'
# worth of requests and five minutes of lifetime at the maintenance threshold.
request_limit=4096
rotation_reserve=1028
renewal_seconds=300
max_archives=64

fail() { echo "KF factory maintenance: $*" >&2; exit 1; }
health() {
    for ((attempt=0; attempt<5; attempt++)); do
        if runuser -u kf-worker -- "$bin/kf-sandbox" factory-health --socket "$socket"; then
            return 0
        fi
        sleep 1
    done
    return 1
}

# Do not take a worker offline if the installed unit cannot confirm readiness.
[[ $(systemctl show -p Type --value kf-worker.service) == notify ]] ||
    fail 'upgrade the worker and its notify unit together before renewal'

shopt -s nullglob
archives=("$factory"/cycles/cycle-*.requests)
if [[ ! -e $pending ]]; then
    systemctl is-active --quiet kf-worker.service || exit 0
    status=$(health) || fail 'health observation failed'
    read -r requests lifetime < <(jq -er '[.remaining_requests, .remaining_lifetime_seconds] | @tsv' <<<"$status")
    if ((requests > rotation_reserve && lifetime > renewal_seconds)); then
        exit 0
    fi
    echo "KF factory maintenance: remaining requests=$requests lifetime_seconds=$lifetime archives=${#archives[@]}/$max_archives"
    touch -- "$pending"
fi

# Registered workers stop accepting claims on SIGTERM and wait for admitted jobs.
systemctl stop kf-worker.service
digest=$(sha256sum -- "$runtime")
digest=${digest%% *}
if systemctl is-active --quiet kf-sandbox-factory.service; then
    clean=$(runuser -u kf-worker -- "$bin/kf-worker" check-stopped \
        --socket "$socket" --factory-config-sha256 "$digest") || fail 'cleanup proof unavailable'
    jq -e '.cleanup_complete == true' <<<"$clean" >/dev/null || fail 'sandbox cleanup incomplete'
fi
systemctl stop kf-sandbox-factory.service

ledger=$factory/requests
used=$(wc -l < "$ledger")
if ((used >= request_limit - rotation_reserve)); then
    # An interrupted archive-before-truncate operation retries the same ID.
    cycle=$(sha256sum -- "$ledger")
    cycle=${cycle%% *}
    archive=$factory/cycles/cycle-$cycle.requests
    if ((${#archives[@]} >= max_archives)) && [[ ! -f $archive ]]; then
        fail "archive capacity exhausted ($max_archives); retained replay IDs require operator maintenance"
    fi
    env -i PATH=/usr/bin:/bin LC_ALL=C "$bin/kf-sandbox" rotate-factory-cycle \
        --config "$runtime" --cycle-id "$cycle"
    archives=("$factory"/cycles/cycle-*.requests)
    echo "KF factory maintenance: replay archives=${#archives[@]}/$max_archives"
fi

systemctl start kf-sandbox-factory.service
status=$(health) || fail 'renewed factory is unavailable'
jq -e --arg digest "$digest" --argjson reserve "$rotation_reserve" --argjson lifetime "$renewal_seconds" '
    .configuration_sha256 == $digest and .cleanup_complete == true and
    .remaining_requests > $reserve and .remaining_lifetime_seconds > $lifetime
' <<<"$status" >/dev/null || fail 'renewed factory did not pass readiness'
rm -- "$pending"
# Type=notify waits for the restarted worker's own heartbeat and (v2) policy ack.
if ! systemctl start kf-worker.service || ! systemctl is-active --quiet kf-worker.service; then
    touch -- "$pending"
    fail 'worker restart or heartbeat confirmation failed'
fi

#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

# Serialize with the database dump and catalog archive, including retries.
backup=${KF_BACKUP_DIR:-/var/backups/kf-onlinejudge}
mkdir -p -m 0700 -- "$backup"
exec 9>"$backup/.backup.lock"
flock -x 9

cursor=$backup/.artifact-cursor
args=()
if [[ -s $cursor ]]; then
    after=$(<"$cursor")
    [[ $after =~ ^[0-9a-f]{64}$ ]] || exit 1
    args=(--after "$after")
fi
next=$(docker exec "${KF_API_CONTAINER:-kf-oj-prod-api-1}" kf-artifacts --cursor-only "${args[@]}")
if [[ $next == complete ]]; then
    rm -f -- "$cursor"
elif [[ $next =~ ^[0-9a-f]{64}$ ]]; then
    printf '%s\n' "$next" > "$cursor.tmp"
    mv -T -- "$cursor.tmp" "$cursor"
else
    exit 1
fi

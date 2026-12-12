#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

pg_container=${KF_PG_CONTAINER:-kf-oj-prod-postgres-1}
pg_user=${KF_PG_USER:-postgres}
pg_db=${KF_PG_DB:-kf_onlinejudge}
catalog=${KF_CATALOG_DIR:-/opt/kf/catalog-state}
backup=${KF_BACKUP_DIR:-/var/backups/kf-onlinejudge}
days=${KF_RETENTION_DAYS:-7}

[[ $days =~ ^[1-9][0-9]{0,4}$ ]] || { echo 'Invalid KF_RETENTION_DAYS' >&2; exit 2; }
catalog=$(realpath -e -- "$catalog")
backup=$(realpath -m -- "$backup")
if [[ ! -d $catalog || $catalog == / || $backup == / || $backup == "$catalog" || $backup == "$catalog/"* ]]; then
    echo 'Catalog must be a directory and backups must be stored outside it' >&2
    exit 2
fi

mkdir -p -m 0700 -- "$backup"
exec 9>"$backup/.backup.lock"
flock -x 9

# Only interrupted staging directories are disposable before publication.
find "$backup" -mindepth 1 -maxdepth 1 -type d -name '.kf-backup-partial.*' -exec rm -rf -- {} +
backup_dirs() {
    find "$backup" -regextype posix-extended -mindepth 1 -maxdepth 1 -type d \
        -regex '.*/kf-backup-[0-9]{8}T[0-9]{6}Z\.[a-zA-Z0-9]{6}' "$@"
}

tmp=$(mktemp -d -- "$backup/.kf-backup-partial.XXXXXX")
trap 'rm -rf -- "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
docker exec "$pg_container" pg_dump --format=custom --no-password \
    --username="$pg_user" --dbname="$pg_db" > "$tmp/postgres.dump"
test -s "$tmp/postgres.dump"
# Read every data block, including those beyond the table of contents.
docker exec -i "$pg_container" pg_restore --format=custom --file=/dev/null < "$tmp/postgres.dump"
# GNU tar stores symlinks as links and does not cross nested mounts.
tar --create --gzip --file="$tmp/catalog-state.tar.gz" --one-file-system \
    --exclude='import-staging' --exclude='./artifacts/.lock' --directory="$catalog" .
tar --list --gzip --file="$tmp/catalog-state.tar.gz" >/dev/null
dump_bytes=$(stat -c %s -- "$tmp/postgres.dump")
catalog_bytes=$(stat -c %s -- "$tmp/catalog-state.tar.gz")
name=kf-backup-$(date -u +%Y%m%dT%H%M%SZ).${tmp##*.}
touch -- "$tmp/.verified"
mv -T -- "$tmp" "$backup/$name"
backup_dirs ! -name "$name" -mmin "+$((days * 1440 - 1))" -exec rm -rf -- {} +
retained=$(backup_dirs -printf '.\n' | wc -l)
printf '{"status":"ok","backup":"%s","bytes":%d,"postgres_bytes":%d,"catalog_bytes":%d,"retained":%d,"retention_days":%d}\n' \
    "$name" "$((dump_bytes + catalog_bytes))" "$dump_bytes" "$catalog_bytes" "$retained" "$days"

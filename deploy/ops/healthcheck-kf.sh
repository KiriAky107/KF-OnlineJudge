#!/usr/bin/env bash
set -Eeuo pipefail

base=${KF_HEALTH_URL:-http://127.0.0.1:18880}
base=${base%/}
pg_container=${KF_PG_CONTAINER:-kf-oj-prod-postgres-1}
pg_user=${KF_PG_USER:-postgres}
pg_db=${KF_PG_DB:-kf_onlinejudge}
backup=${KF_BACKUP_DIR:-/var/backups/kf-onlinejudge}
max_age=${KF_BACKUP_MAX_AGE_SECONDS:-129600}
curl_args=(--silent --fail --connect-timeout 3 --max-time 8)

status=ok
health=false
ready=false
online=null
router=null
letters=null
disk=null
artifacts=null
backup_age=null

check_json() {
    curl "${curl_args[@]}" -- "$base$1" | jq -es "length == 1 and (.[0] | $2)" >/dev/null
}
if check_json /healthz '.status == "ok" and .redis == "connected"'; then
    health=true
else
    status=failed
fi
if check_json /api/v1/submissions/readiness '. == true'; then
    ready=true
else
    status=failed
fi

# Use the database clock for both endpoints. Replay one minute across
# successful probes. A failed query must never move the watermark forward.
watermark=${KF_HEALTH_WATERMARK:-${STATE_DIRECTORY:-/var/lib/kf-healthcheck}/dead-letters}
since=0
if [[ -e $watermark ]]; then
    if ! read -r since < "$watermark" || [[ ! $since =~ ^[1-9][0-9]{0,10}$ ]]; then
        status=failed
        since=0
    fi
fi
if row=$(timeout 10s docker exec -i -e 'PGOPTIONS=-c statement_timeout=5000' "$pg_container" \
    psql --no-psqlrc --no-password --quiet --tuples-only --no-align --field-separator='|' \
    --set=ON_ERROR_STOP=1 --set=since="$since" --username="$pg_user" --dbname="$pg_db" <<'SQL'
-- Match Coordinator readiness in dynamic mode, including fully busy nodes.
-- In compat/shadow a v2 heartbeat must never substitute for a legacy consumer.
WITH capacity AS (
  SELECT count(*) FILTER (WHERE ready_slots > 0) AS ready_nodes,
         coalesce(sum(ready_slots), 0) AS ready_slots,
         coalesce(sum(free_slots), 0) AS free_slots,
         count(diagnostic_id) AS active_diagnostics
  FROM judge_router_capacity
)
SELECT
  CASE WHEN mode = 'dynamic' THEN ready_nodes ELSE
    (SELECT count(*) FROM judge_nodes
     WHERE control_version = 1 AND status = 'online' AND deleted_at IS NULL
       AND last_heartbeat_at > statement_timestamp() - interval '15 seconds')
  END,
  (SELECT count(*) FROM evaluations
   WHERE dead_lettered_at >= CASE
     WHEN :'since'::bigint > 0 THEN least(to_timestamp(:'since'::bigint) - interval '1 minute',
                                          statement_timestamp() - interval '5 minutes')
     ELSE statement_timestamp() - interval '6 minutes' END),
  floor(extract(epoch FROM statement_timestamp()))::bigint,
  json_build_object('mode', mode, 'strategy', strategy, 'v2_ready_slots', ready_slots,
                    'v2_free_slots', free_slots, 'active_diagnostics', active_diagnostics)
FROM judge_router CROSS JOIN capacity WHERE singleton;
SQL
) && [[ $row =~ ^([0-9]+)\|([0-9]+)\|([1-9][0-9]{0,10})\|(.+)$ ]] &&
    router=$(jq -ce 'select(.mode and .strategy)' <<< "${BASH_REMATCH[4]}"); then
    online=${BASH_REMATCH[1]}
    letters=${BASH_REMATCH[2]}
    until_epoch=${BASH_REMATCH[3]}
    if ! tmp=$(mktemp -- "$watermark.XXXXXX") ||
       ! printf '%s\n' "$until_epoch" > "$tmp" ||
       ! mv -f -- "$tmp" "$watermark"; then
        [[ -z ${tmp:-} ]] || rm -f -- "$tmp"
        status=failed
    fi
    (( online >= 1 && letters == 0 )) || status=failed
else
    router=null
    status=failed
fi

if usage=$(LC_ALL=C df --output=pcent / | tail -n 1) && [[ $usage =~ ^[[:space:]]*([0-9]+)%$ ]]; then
    disk=${BASH_REMATCH[1]}
    (( disk < 80 )) || status=failed
else
    status=failed
fi

# Read the API container's effective quotas, including Compose overrides.
if usage=$(timeout 15s docker exec "${KF_API_CONTAINER:-kf-oj-prod-api-1}" kf-artifacts --usage |
    jq -ces 'select(length == 1) | .[0] |
        select([.files, .bytes, .max_files, .max_bytes, .disk_percent] |
            all(type == "number" and . >= 0))'); then
    artifacts=$usage
    jq -e '.files * 5 < .max_files * 4 and .bytes * 5 < .max_bytes * 4 and .disk_percent < 80' \
        <<< "$usage" >/dev/null || status=failed
else
    status=failed
fi

# The marker travels with the pair in the atomic directory rename.
latest=0
for dir in "$backup"/kf-backup-*; do
    [[ ${dir##*/} =~ ^kf-backup-[0-9]{8}T[0-9]{6}Z\.[a-zA-Z0-9]{6}$ ]] || continue
    [[ -s $dir/postgres.dump && -s $dir/catalog-state.tar.gz && -f $dir/.verified ]] || continue
    if stamp=$(stat -c %Y -- "$dir/.verified") && (( stamp > latest )); then
        latest=$stamp
    fi
done
if (( latest > 0 )) && [[ $max_age =~ ^[1-9][0-9]{0,8}$ ]]; then
    backup_age=$(( $(date +%s) - latest ))
    (( backup_age >= 0 && backup_age <= max_age )) || status=failed
else
    status=failed
fi

printf -v summary '{"status":"%s","healthz":%s,"submissions_ready":%s,"online_judge_nodes":%s,"router":%s,"dead_letters_in_window":%s,"root_disk_percent":%s,"artifacts":%s,"backup_age_seconds":%s}' \
    "$status" "$health" "$ready" "$online" "$router" "$letters" "$disk" "$artifacts" "$backup_age"
printf '%s\n' "$summary"
if [[ $status == failed ]]; then
    if [[ -n ${KF_ALERT_WEBHOOK_URL:-} ]] && ! curl "${curl_args[@]}" \
        --header 'Content-Type: application/json' --data-binary "$summary" \
        --output /dev/null -- "$KF_ALERT_WEBHOOK_URL"; then
        echo 'KF healthcheck webhook delivery failed' >&2
    fi
    exit 1
fi

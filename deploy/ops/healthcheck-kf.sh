#!/usr/bin/env bash
set -Eeuo pipefail

base=${KF_HEALTH_URL:-http://127.0.0.1:18880}
base=${base%/}
pg_container=${KF_PG_CONTAINER:-kf-oj-prod-postgres-1}
pg_user=${KF_PG_USER:-postgres}
pg_db=${KF_PG_DB:-kf_onlinejudge}
curl_args=(--silent --fail --connect-timeout 3 --max-time 8)

status=ok
health=false
ready=false
online=null
letters=null
disk=null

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

# Match the platform's 15-second judge-node heartbeat TTL. Dead letters in
# the preceding timer interval are actionable even if a retry later succeeds.
if row=$(timeout 10s docker exec -i -e 'PGOPTIONS=-c statement_timeout=5000' "$pg_container" \
    psql --no-psqlrc --no-password --quiet --tuples-only --no-align --field-separator='|' \
    --set=ON_ERROR_STOP=1 --username="$pg_user" --dbname="$pg_db" <<'SQL'
SELECT
  (SELECT count(*) FROM judge_nodes
   WHERE status = 'online' AND deleted_at IS NULL
     AND last_heartbeat_at > statement_timestamp() - interval '15 seconds'),
  (SELECT count(*) FROM evaluations
   WHERE dead_lettered_at > statement_timestamp() - interval '5 minutes');
SQL
) && [[ $row =~ ^([0-9]+)\|([0-9]+)$ ]]; then
    online=${BASH_REMATCH[1]}
    letters=${BASH_REMATCH[2]}
    (( online >= 1 && letters == 0 )) || status=failed
else
    status=failed
fi

if usage=$(LC_ALL=C df --output=pcent / | tail -n 1) && [[ $usage =~ ^[[:space:]]*([0-9]+)%$ ]]; then
    disk=${BASH_REMATCH[1]}
    (( disk < 80 )) || status=failed
else
    status=failed
fi

printf -v summary '{"status":"%s","healthz":%s,"submissions_ready":%s,"online_judge_nodes":%s,"dead_letters_last_5m":%s,"root_disk_percent":%s}' \
    "$status" "$health" "$ready" "$online" "$letters" "$disk"
printf '%s\n' "$summary"
if [[ $status == failed ]]; then
    if [[ -n ${KF_ALERT_WEBHOOK_URL:-} ]] && ! curl "${curl_args[@]}" \
        --header 'Content-Type: application/json' --data-binary "$summary" \
        --output /dev/null -- "$KF_ALERT_WEBHOOK_URL"; then
        echo 'KF healthcheck webhook delivery failed' >&2
    fi
    exit 1
fi

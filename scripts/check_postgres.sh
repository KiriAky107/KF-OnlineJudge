#!/usr/bin/env bash
# Trusted, disposable runner only. Never connect to a pre-existing cluster.
set -euo pipefail
cd "$(dirname "$0")/.."
password=$(openssl rand -hex 24)
container=$(docker run --rm -d --tmpfs /var/lib/postgresql:rw,size=512m \
    -p 127.0.0.1::5432 -e POSTGRES_DB=kf_onlinejudge -e POSTGRES_PASSWORD="$password" \
    postgres:18.6-bookworm)
trap 'docker stop -t 5 "$container" >/dev/null' EXIT
port=$(docker port "$container" 5432/tcp)
for _ in {1..30}; do
    if docker exec "$container" pg_isready -q -h 127.0.0.1 -U postgres; then break; fi
    sleep 1
done
pg=(docker exec -i -e PGPASSWORD="$password" "$container" psql -X -w -q -v ON_ERROR_STOP=1
    -h 127.0.0.1 -d kf_onlinejudge)
docker exec -i -e KF_PLATFORM_DB_PASSWORD="$password" -e KF_MIGRATOR_DB_PASSWORD="$password" \
    -e KF_OUTBOX_DB_PASSWORD="$password" -e KF_COORDINATOR_DB_PASSWORD="$password" \
    -e KF_LEARNING_DB_PASSWORD="$password" -e KF_IDENTITY_DB_PASSWORD="$password" \
    "$container" psql -X -w -q -v ON_ERROR_STOP=1 -U postgres -d kf_onlinejudge \
    < deploy/provision-platform.sql
(
    cd backend
    export KF_OJ_DATABASE_URL="postgresql+asyncpg://kf_migrator:$password@$port/kf_onlinejudge"
    "${UV:-uv}" run --locked alembic upgrade head
    "${UV:-uv}" run --locked alembic current --check-heads
)
"${pg[@]}" -U kf_platform -c 'SELECT * FROM judge_router_capacity LIMIT 0;
    SELECT snapshot,telemetry FROM judge_node_sessions LIMIT 0;
    BEGIN; SELECT pg_advisory_xact_lock(1262907471,0);
    UPDATE judge_router SET strategy=strategy WHERE singleton; ROLLBACK;'
"${pg[@]}" -U kf_coordinator -c 'SELECT c.*,s.snapshot,n.allowed_languages
    FROM judge_router_capacity c JOIN judge_nodes n USING(node_id)
    JOIN judge_node_sessions s ON s.node_id=c.node_id AND s.epoch=c.session_epoch LIMIT 0;
    SELECT priority,skipped FROM judge_dispatch_lanes LIMIT 0'
"${pg[@]}" -U kf_outbox -c 'SELECT upsolving FROM submissions LIMIT 0;
    SELECT key FROM rated_contests LIMIT 0'
"${pg[@]}" -U kf_learning -c 'SELECT key,starts_at,ends_at FROM scheduled_contests LIMIT 0'
"${pg[@]}" -U kf_identity -c "SELECT 1 / has_function_privilege(
    'public.kf_manage_account_authority(text,text)','EXECUTE')::int"
switch_mode() {
    "${pg[@]}" -U kf_migrator -v expected_revision="$1" -v source="$2" -v target="$3" \
        < deploy/ops/switch-judge-router.sql
}
switch_mode 1 compat dynamic
"${pg[@]}" -U postgres -v since=0 -v previous='{}' -v max_wait=600 < deploy/ops/healthcheck-kf.sql
if switch_mode 1 dynamic compat 2>/dev/null; then exit 1; fi
switch_mode 2 dynamic compat

# conftest creates a separate empty database for each acceptance case.
export KF_OJ_TEST_POSTGRES="postgresql+asyncpg://postgres:$password@$port/postgres"
cd backend
"${UV:-uv}" run --locked pytest -q tests/test_worker_registration.py tests/test_contest_rejudge.py \
    tests/test_batch_rejudge.py tests/test_database_foundation.py::test_router_checks_match_catalog \
    'tests/test_coordinator.py::test_dynamic_pull_reserves_each_node_and_fences_policy[capacity]' \
    'tests/test_coordinator.py::test_dynamic_pull_reserves_each_node_and_fences_policy[central]'

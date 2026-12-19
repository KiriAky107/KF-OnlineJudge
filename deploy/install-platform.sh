#!/usr/bin/env bash
set -Eeuo pipefail
# Avoid sending credentials to a caller's shell trace.
set +x
umask 077

usage() {
    echo 'Usage: install-platform.sh [--domain DOMAIN] [--caddy] [--runtime-lock FILE] [--enable-spj] [--admin USERNAME]'
}

domain=${KF_SITE_DOMAIN:-}
catalog=${KF_CATALOG_DIR:-}
runtime_lock=()
spj=false
admin=
caddy=()
while (($#)); do
    case $1 in
        --domain|--runtime-lock|--admin)
            (($# >= 2)) || { usage >&2; exit 2; }
            case $1 in
                --domain) domain=$2 ;;
                --runtime-lock) runtime_lock=(--slurpfile lock "$(realpath -e -- "$2")") ;;
                --admin) admin=$2 ;;
            esac
            shift ;;
        --caddy) caddy=(--profile caddy) ;;
        --enable-spj) spj=true ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
    shift
done
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
docker compose version >/dev/null
for tool in jq openssl flock; do command -v "$tool" >/dev/null; done
[[ -z $admin || $admin =~ ^[a-z0-9_]{3,24}$ ]] || { echo 'Invalid administrator name' >&2; exit 2; }
mkdir -p -- data
exec 9>data/.platform-install.lock
flock -x 9

if [[ ! -e .env.prod && ! -L .env.prod ]]; then
    if [[ ! $domain =~ ^([a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?\.)+[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?$ ]]; then
        echo 'Set a public DNS hostname with --domain or KF_SITE_DOMAIN' >&2
        exit 2
    fi
    catalog=${catalog:-/opt/kf/catalog-state}
    if [[ ! $catalog =~ ^/[a-zA-Z0-9_./-]+$ || $(realpath -m -- "$catalog") != "$catalog" ]]; then
        echo 'KF_CATALOG_DIR must be a canonical absolute path' >&2
        exit 2
    fi
    tmp=$(mktemp .env.prod.XXXXXX)
    trap 'rm -f -- "$tmp"' EXIT
    hex_secret() {
        local value
        value=$(openssl rand -hex 32) || return
        printf 'KF_%s=%s\n' "$1" "$value"
    }
    fernet_key() {
        local value
        value=$(openssl rand -base64 32 | tr '+/' '-_') || return
        printf 'KF_%s=%s\n' "$1" "$value"
    }
    {
        printf 'KF_SITE_DOMAIN=%s\nKF_CATALOG_DIR=%s\n' "$domain" "$catalog"
        for key in POSTGRES_PASSWORD PLATFORM_DB_PASSWORD OUTBOX_DB_PASSWORD LEARNING_DB_PASSWORD COORDINATOR_DB_PASSWORD MIGRATOR_DB_PASSWORD IDENTITY_DB_PASSWORD RABBITMQ_PASSWORD REDIS_PASSWORD COORDINATOR_TOKEN; do
            hex_secret "$key"
        done
        # KF sessions carry independent random tokens. Fernet keys protect
        # stored provider, SMTP and batch account credentials.
        for key in LEARNING_MODEL_ENCRYPTION_KEY SMTP_ENCRYPTION_KEY BATCH_PASSWORD_KEY; do
            fernet_key "$key"
        done
    } > "$tmp"
    mv -T -- "$tmp" .env.prod
    trap - EXIT
fi
if [[ -L .env.prod || ! -f .env.prod || $(stat -c %a .env.prod) != 600 ]]; then
    echo 'deploy/.env.prod must be a regular private file (0600)' >&2
    exit 2
fi
# Upgrade existing private environments without rotating any service credentials.
if ! grep -q '^KF_OUTBOX_DB_PASSWORD=' .env.prod; then
    tmp=$(mktemp .env.prod.XXXXXX)
    trap 'rm -f -- "$tmp"' EXIT
    cp -- .env.prod "$tmp"
    password=$(openssl rand -hex 32)
    printf '\nKF_OUTBOX_DB_PASSWORD=%s\n' "$password" >> "$tmp"
    unset password
    mv -T -- "$tmp" .env.prod
    trap - EXIT
fi
# Compose prioritizes exported variables over its env file. Keep the persisted
# domain authoritative once initialized.
unset KF_SITE_DOMAIN
saved_catalog=$(sed -n 's/^KF_CATALOG_DIR=//p' .env.prod)
saved_catalog=${saved_catalog:-/opt/kf/catalog-state}
if [[ ! $saved_catalog =~ ^/[a-zA-Z0-9_./-]+$ || $(realpath -m -- "$saved_catalog") != "$saved_catalog" ||
      ( -n $catalog && $catalog != "$saved_catalog" ) ]]; then
    echo 'KF_CATALOG_DIR differs from the initialized canonical path in .env.prod' >&2
    exit 2
fi
catalog=$saved_catalog
if [[ ! -d $catalog ]]; then
    install -d -m 0755 -- "$catalog"
fi
if (("${#runtime_lock[@]}")) || [[ ! -s data/prod-admission.json ]]; then
    if [[ $spj == true && ${#runtime_lock[@]} == 0 ]]; then
        echo '--enable-spj requires --runtime-lock' >&2
        exit 2
    fi
    if (("${#runtime_lock[@]}" == 0)); then
        runtime_lock=(--argjson lock '[]')
    fi
    tmp=$(mktemp data/.admission.XXXXXX)
    trap 'rm -f -- "$tmp"' EXIT
    jq "${runtime_lock[@]}" --argjson spj "$spj" --argjson pinned_only false -ce -f judge-admission.jq \
        judge.admission.example.json > "$tmp"
    chmod 0644 "$tmp"
    if cmp -s "$tmp" data/prod-admission.json; then
        rm -- "$tmp"
    else
        mv -T -- "$tmp" data/prod-admission.json
    fi
    trap - EXIT
elif [[ $spj == true ]]; then
    echo '--enable-spj requires --runtime-lock' >&2
    exit 2
fi

export KF_JUDGE_ADMISSION
KF_JUDGE_ADMISSION=$(<data/prod-admission.json)
export KF_CATALOG_DIR=$catalog
compose=(docker compose --env-file .env.prod -f compose.prod.full.yml "${caddy[@]}")
for key in POSTGRES_PASSWORD PLATFORM_DB_PASSWORD OUTBOX_DB_PASSWORD LEARNING_DB_PASSWORD COORDINATOR_DB_PASSWORD MIGRATOR_DB_PASSWORD IDENTITY_DB_PASSWORD RABBITMQ_PASSWORD REDIS_PASSWORD COORDINATOR_TOKEN LEARNING_MODEL_ENCRYPTION_KEY SMTP_ENCRYPTION_KEY BATCH_PASSWORD_KEY; do
    unset "KF_$key"
done
"${compose[@]}" config --quiet
"${compose[@]}" build web api coordinator
"${compose[@]}" up -d --wait --wait-timeout 180 postgres rabbitmq redis
psql=("${compose[@]}" exec -T postgres psql --no-psqlrc --no-password --set=ON_ERROR_STOP=1 -q -U postgres -d kf_onlinejudge)
if ! "${psql[@]}" < provision-platform.sql >/dev/null 2>&1; then
    echo 'PostgreSQL role provisioning failed' >&2
    exit 1
fi
if ! "${compose[@]}" run --rm --no-deps migrate >/dev/null 2>&1; then
    echo 'Alembic upgrade head failed' >&2
    exit 1
fi
"${compose[@]}" run --rm --no-deps --user 0:0 setup \
    install -d -m 0700 -o 10001 -g 10001 \
    /opt/kf/catalog-state/artifacts /opt/kf/catalog-state/import-staging
if [[ -n $admin ]]; then
    exists=$("${psql[@]}" -tA --set="username=$admin" <<'SQL'
SELECT EXISTS (SELECT FROM accounts WHERE username = :'username');
SQL
)
    if [[ $exists == f ]]; then
        "${compose[@]}" run --rm --no-deps setup kf-accounts create "$admin"
    fi
    "${compose[@]}" run --rm --no-deps setup kf-accounts bootstrap-admin "$admin"
fi
# Keep just the last deployed Vite assets for tabs still using its lazy imports.
web=$("${compose[@]}" ps -a -q web)
new_image=$(docker image inspect -f '{{.Id}}' kf-oj-web:prod)
old_image=
if [[ -n $web ]]; then old_image=$(docker inspect -f '{{.Image}}' "$web"); fi
if [[ -n $old_image && $old_image != "$new_image" ]]; then
    tmp=$(mktemp -d data/previous-assets.XXXXXX)
    trap 'rm -rf -- "$tmp"' EXIT
    docker cp "$web:/usr/share/nginx/html/assets/." "$tmp/"
    chmod 0755 "$tmp"
    rm -rf -- data/previous-assets
    mv -T -- "$tmp" data/previous-assets
    trap - EXIT
else
    mkdir -p -m 0755 data/previous-assets
fi
"${compose[@]}" up -d --no-build --wait --wait-timeout 180
printf '%s\n' \
    'Platform services started. See deploy/README.md for HTTPS, node registration and timers.' \
    'Register a judge node before checking submissions readiness.' \
    'If no administrator was created, rerun with --admin USERNAME.'

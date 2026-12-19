#!/usr/bin/env bash
set -Eeuo pipefail
set +x
umask 077

usage() {
    echo 'Usage: install-judge-node.sh --image IMAGE --node-id UUID --node-token TOKEN --platform-url HTTPS_ORIGIN --coordinator-url HTTPS_ORIGIN [--amqp-url AMQPS_URL] [--tls-ca-file PEM] [--enable-spj] [--node-tags TAG,TAG,...]'
    echo 'For v2 registration replace node credentials and AMQP with --enrollment-file FILE (0600) --region LABEL.'
    echo 'Add --dynamic-pull to enrollment to activate session-bound pulls when cluster mode is dynamic.'
    echo 'Without it the node only observes. Select observe, score, fair or immediate in the admin panel.'
    echo 'Use --diagnostics off|read|maintenance for both template and enrollment (default off).'
    echo 'Render an enrollment request offline with --template-lock LOCK_JSON --region LABEL [--enable-spj] [--node-tags TAG,...].'
    echo 'See deploy/multi-node.md for proxy rules, readiness checks and rollback.'
    echo 'Inputs can also be supplied as KF_JUDGE_IMAGE, KF_NODE_ID, KF_NODE_TOKEN, KF_PLATFORM_URL, KF_COORDINATOR_URL, KF_AMQP_URL, KF_TLS_CA_FILE and KF_NODE_TAGS.'
}
image=${KF_JUDGE_IMAGE:-}
node_id=${KF_NODE_ID:-}
node_token=${KF_NODE_TOKEN:-}
platform_url=${KF_PLATFORM_URL:-}
coordinator_url=${KF_COORDINATOR_URL:-}
amqp_url=${KF_AMQP_URL:-}
tls_ca=${KF_TLS_CA_FILE:-}
node_tags=${KF_NODE_TAGS:-}
ticket_file=
template_lock=
region=
pull_enabled=false
diagnostics=off
spj=false
while (($#)); do
    case $1 in
        --image|--node-id|--node-token|--platform-url|--coordinator-url|--amqp-url|--tls-ca-file|--node-tags|--enrollment-file|--template-lock|--region|--diagnostics)
            (($# >= 2)) || { usage >&2; exit 2; }
            case $1 in
                --enrollment-file) ticket_file=$2 ;;
                --template-lock) template_lock=$2 ;;
                --region) region=$2 ;;
                --diagnostics) diagnostics=$2 ;;
                --node-tags) node_tags=$2 ;;
                --image) image=$2 ;;
                --node-id) node_id=$2 ;;
                --node-token) node_token=$2 ;;
                --platform-url) platform_url=$2 ;;
                --coordinator-url) coordinator_url=$2 ;;
                --amqp-url) amqp_url=$2 ;;
                --tls-ca-file) tls_ca=$(realpath -e -- "$2") ;;
            esac
            shift ;;
        --enable-spj) spj=true ;;
        --dynamic-pull) pull_enabled=true ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
    shift
done
die() { echo "$1" >&2; exit 2; }
require_maintained_worker() {
    local help
    help=$("$1/bin/kf-worker" serve --help) && [[ $help == *--maintained-factory* ]] ||
        die 'The judge image must support managed factory renewal'
}

case $diagnostics in
    off) actions='[]' ;;
    read) actions='["config_summary","factory_health"]' ;;
    maintenance) actions='["config_summary","factory_health","runtime_mount","sandbox_smoke"]' ;;
    *) die 'Unknown diagnostic scope' ;;
esac
if [[ $diagnostics != off && -z $template_lock && -z $ticket_file ]]; then
    die 'Remote diagnostics require an enrollment template and session credentials'
fi

tags=$(jq -cen --arg tags "$node_tags" '
    $tags | split(",")
    | select(length <= 16 and length == (unique | length)
             and all(.[]; test("^[a-z0-9][a-z0-9_-]{0,31}$") and (contains("\n") | not)))
') || die 'Supply up to 16 distinct comma-separated node tags using lowercase letters, digits, _ and -'

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
render_settings() {
    jq -ce --slurpfile lock "$lock" --argjson spj "$spj" --argjson pinned_only "$spj" \
        -f "$source_dir/judge-admission.jq" \
        "$source_dir/judge.admission.example.json" > "$tmp/admission.json"
    jq -e --slurpfile lock "$lock" --argjson spj "$spj" '
        .image_root = "/var/lib/kf-judge/images/legacy-gnu"
        | .delegated_cgroup_root = "/sys/fs/cgroup/kfonlinejudge.slice/kf-judge-tasks"
        | .identities.worker_uid = 1202 | .identities.worker_gid = 1202
        | .allow_spj = $spj
        | .runtime_images |= [range(3) as $i | .[$i]
            | ["gnu", "python313", "java21"][$i] as $name
            | .image_root = ("/var/lib/kf-judge/images/" + $name)
            | .runtime_identity = $lock[0].images[$name].identity]
        | if $spj then
            .image_root = .runtime_images[0].image_root
            | .runtime_identity = .runtime_images[0].runtime_identity
            | del(.runtime_images[0])
          else . end
    ' "$source_dir/sandbox.managed.runtime.example.json" > "$tmp/runtime.json"
    if [[ -z $template_lock && -z $ticket_file ]]; then return; fi
    jq -en --slurpfile runtime "$tmp/runtime.json" --slurpfile admission "$tmp/admission.json" \
        --argjson actions "$actions" \
        --arg catalog "$(sha256sum < "$lock" | cut -d' ' -f1)" \
        --arg factory "$(sha256sum < "$tmp/runtime.json" | cut -d' ' -f1)" '
        $runtime[0].aggregate as $a | $admission[0] as $p |
        {capacity_slots: 1, factory_max_runs: $runtime[0].max_concurrent_runs,
         task_cpu_millicores: (1000*$a.task_cpu_quota_us/$a.cpu_period_us | ceil),
         resource_budget: {cpu_millicores: (1000*($a.cpu_quota_us-$a.supervisor_cpu_quota_us)/$a.cpu_period_us | floor),
                           memory_bytes: ($a.memory_bytes-$a.supervisor_memory_bytes)},
         admission: $p, manifest_versions: (if $p.legacy then [1,2] else [2] end),
         supported_languages: [$p.multi_runtime.capabilities[].language],
         checker_modes: ($p.multi_runtime.checker_modes // []), file_io: true,
         factory_config_digest: $factory, runtime_catalog_digest: $catalog}
        | if $actions == [] then . else .supported_actions = $actions end
    ' > "$tmp/capabilities.json"
}

if [[ $pull_enabled == true && ( -z $ticket_file || -n $template_lock ) ]]; then
    die '--dynamic-pull requires --enrollment-file'
fi
if [[ -n $ticket_file || -n $template_lock ]]; then
    [[ $region =~ ^[a-z0-9][a-z0-9_-]{0,31}$ ]] || die 'Supply an approved region'
fi
if [[ -n $template_lock ]]; then
    lock=$(realpath -e -- "$template_lock")
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT
    render_settings
    jq --arg region "$region" --argjson tags "$tags" \
        '{template: {region:$region,tags:$tags,capabilities:.}}' "$tmp/capabilities.json"
    exit 0
fi

if ((EUID != 0)) || [[ $(uname -m) != x86_64 || $(stat -fc %T /sys/fs/cgroup) != cgroup2fs || ! -d /run/systemd/system ]]; then
    die 'Install on an x86-64 Linux systemd host with unified cgroup v2, as root'
fi
for controller in cpu memory pids; do
    grep -qw "$controller" /sys/fs/cgroup/cgroup.controllers || die "Missing cgroup controller: $controller"
done
for tool in docker jq flock sha256sum systemctl systemd-escape; do command -v "$tool" >/dev/null; done
if [[ -z $ticket_file && -z $node_token && -t 0 ]]; then
    read -rs -p 'Node token: ' node_token
    printf '\n' >&2
fi
origin='^https://(\[[0-9A-Fa-f:]+\]|[a-zA-Z0-9.-]+)(:[0-9]+)?/?$'
if [[ -n $ticket_file ]]; then
    [[ -f $ticket_file && ! -L $ticket_file && $(stat -c %a -- "$ticket_file") == 600 &&
       -z $node_id && -z $node_token && -z $amqp_url ]] ||
        die 'Use a regular 0600 enrollment file without node credentials or AMQP'
    jq -eRs 'test("^[0-9a-f]{64}\\n?$")' < "$ticket_file" >/dev/null || die 'Invalid ticket file'
elif [[ ! $node_id =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ||
    ! $node_token =~ ^[0-9a-f]{64}$ ]]; then
    die 'Supply the registered node ID and token'
fi
if [[ -z $image || ! $platform_url =~ $origin || ! $coordinator_url =~ $origin ||
    ( -n $amqp_url && $amqp_url != amqps://* ) || ( -n $tls_ca && ! -f $tls_ca ) ]]; then
    die 'Check the approved image, both HTTPS origins, optional AMQPS URL and TLS CA file'
fi

config=/etc/kf-judge
payload=/opt/kf-judge
state=/var/lib/kf-judge
units=/etc/systemd/system
install -d -m 0750 -- "$config"
exec 9>"$config/.install.lock"
flock -x 9
tmp=$(mktemp -d "$config/.install.XXXXXX")
stage=
container=
cleanup() {
    if [[ -n $container ]]; then docker rm "$container" >/dev/null 2>&1 || true; fi
    if [[ -n $stage ]]; then rm -rf -- "$stage"; fi
    rm -rf -- "$tmp"
}
trap cleanup EXIT

if ! docker image inspect -- "$image" >/dev/null 2>&1; then
    docker pull -- "$image"
fi
image_id=$(docker image inspect --format '{{.Id}}' -- "$image")
if [[ -e $payload || -L $payload ]]; then
    [[ ! -L $payload && -f $payload/image-id && $(<"$payload/image-id") == "$image_id" ]] ||
        die 'Existing judge payload differs. Drain the node and use a new installation for replacement'
    require_maintained_worker "$payload"
else
    stage=$(mktemp -d /opt/.kf-judge.XXXXXX)
    container=$(docker create -- "$image_id")
    docker cp "$container:/opt/kf-judge/." "$stage/"
    docker rm "$container" >/dev/null
    container=
    test -x "$stage/bin/kf-sandbox" && test -x "$stage/bin/kf-worker"
    require_maintained_worker "$stage"
    (cd -- "$stage/images" && sha256sum --strict --check SHA256SUMS)
    chmod 0755 "$stage"
    printf '%s\n' "$image_id" > "$stage/image-id"
    mv -T -- "$stage" "$payload"
    stage=
fi

if ! getent group kf-worker >/dev/null; then groupadd --system --gid 1202 kf-worker; fi
if ! id kf-worker >/dev/null 2>&1; then
    useradd --system --uid 1202 --gid 1202 --home-dir /nonexistent --shell /usr/sbin/nologin kf-worker
fi
[[ $(id -u kf-worker) == 1202 && $(id -g kf-worker) == 1202 && $(getent group kf-worker | cut -d: -f3) == 1202 ]] ||
    die 'The fixed sandbox worker UID and GID 1202 are required'
! getent passwd 100000 >/dev/null && ! getent group 100000 >/dev/null ||
    die 'The sandbox task UID and GID 100000 must be reserved'
chgrp kf-worker "$config"
install -d -m 0711 -- "$state"
install -d -m 0700 -- "$state/tasks"
install -d -m 0755 -- "$state/images"
install -d -m 0700 -o kf-worker -g kf-worker -- "$state/worker"

lock=$payload/images/lock.json
render_settings
# Read credentials on stdin instead of passing them as jq command-line arguments.
printf '%s\n' "$node_token" "$amqp_url" | jq -nR \
    --argjson tags "$tags" --arg node_id "$node_id" --arg platform_url "$platform_url" \
    --arg coordinator_url "$coordinator_url" --arg tls_ca_file "$tls_ca" \
    --slurpfile admission "$tmp/admission.json" '
    {node_id: $node_id, node_token: input, platform_url: $platform_url,
     coordinator_url: $coordinator_url, amqp_url: input,
     socket: "/var/lib/kf-judge/factory/control.sock", staging: "/var/lib/kf-judge/worker",
     admission: $admission[0], control_timeout_ms: 5000}
    | if $tags == [] then . else .node_tags = $tags end
    | if $tls_ca_file == "" then . else .tls_ca_file = $tls_ca_file end
' > "$tmp/worker.json"

if [[ -n $ticket_file ]]; then
    jq --argjson pull "$pull_enabled" --arg region "$region" --arg host "$(hostname)" --slurpfile caps "$tmp/capabilities.json" '
        del(.node_id,.node_token,.amqp_url)
        | .shadow_registration = ($caps[0] | {task_cpu_millicores,resource_budget,runtime_catalog_digest,
            region:$region,hostname:$host,requested_weight:100,identity_dir:"/var/lib/kf-judge/identity"})
        | if $caps[0].supported_actions then .shadow_registration.supported_actions=$caps[0].supported_actions else . end
        | if $pull then .shadow_registration.pull_enabled = true else . end
    ' "$tmp/worker.json" > "$tmp/shadow.json"
    mv "$tmp/shadow.json" "$tmp/worker.json"
fi

for file in runtime.json worker.json; do
    if [[ -e $config/$file || -L $config/$file ]]; then
        [[ ! -L $config/$file ]] && cmp -s -- "$tmp/$file" "$config/$file" ||
            die "Existing $file differs. Drain the node before replacing its configuration"
    fi
done
if [[ -n $ticket_file ]]; then
    [[ ! -e $state/identity && ! -L $state/identity ]] || die 'Existing identity must not be overwritten'
    mkdir -m 0700 "$state/identity"
    install -m 0600 -o kf-worker -g kf-worker -- "$ticket_file" "$state/identity/ticket"
    chown kf-worker:kf-worker "$state/identity"
fi
if [[ ! -f $config/runtime.json ]]; then
    install -m 0600 "$tmp/runtime.json" "$config/runtime.json"
fi
if [[ ! -f $config/worker.json ]]; then
    install -m 0600 -o kf-worker -g kf-worker "$tmp/worker.json" "$config/worker.json"
fi

mount_units=()
for runtime in legacy-gnu gnu python313 java21; do
    where=$state/images/$runtime
    install -d -m 0755 "$where"
    name=$(systemd-escape --path --suffix=mount "$where")
    cat > "$tmp/$name" <<MOUNT
[Unit]
Description=KF immutable $runtime runtime image

[Mount]
What=$payload/images/$runtime.squashfs
Where=$where
Type=squashfs
Options=loop,ro,nosuid,nodev
MOUNT
    install -m 0644 "$tmp/$name" "$units/$name"
    mount_units+=("$name")
done
install -m 0644 "$source_dir/release/kfonlinejudge.slice" "$units/kfonlinejudge.slice"
install -m 0755 "$source_dir/prepare-judge-node.sh" "$payload/bin/prepare-judge-node.sh"
install -m 0755 "$source_dir/maintain-judge-factory.sh" "$payload/bin/maintain-judge-factory.sh"
install -m 0644 "$source_dir/kf-sandbox-factory.service" "$units/kf-sandbox-factory.service"
install -m 0644 "$source_dir"/kf-sandbox-factory-maintenance.{service,timer} "$units/"
install -d -m 0755 "$units/kf-sandbox-factory.service.d"
cat > "$tmp/10-judge-node.conf" <<UNIT
[Unit]
Requires=${mount_units[*]}
After=${mount_units[*]}

[Service]
Slice=kfonlinejudge.slice
ExecStartPre=$payload/bin/prepare-judge-node.sh
ExecStart=
ExecStart=/usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C $payload/bin/kf-sandbox factory --config $config/runtime.json --lifetime-seconds 3600 --max-requests 4096
ExecStartPost=/bin/bash -ec 'for ((attempt=0; attempt<30; attempt++)); do /usr/sbin/runuser -u kf-worker -- /opt/kf-judge/bin/kf-sandbox factory-health --socket /var/lib/kf-judge/factory/control.sock >/dev/null 2>&1 && exit 0; sleep 1; done; exit 1'
TimeoutStartSec=60
Restart=always
RestartSec=3s
UNIT
install -m 0644 "$tmp/10-judge-node.conf" "$units/kf-sandbox-factory.service.d/10-judge-node.conf"
cat > "$tmp/kf-worker.service" <<'UNIT'
[Unit]
Description=KF registered judge worker
Wants=network-online.target kf-sandbox-factory.service
After=network-online.target kf-sandbox-factory.service

[Service]
Type=notify
NotifyAccess=main
TimeoutStartSec=60s
User=kf-worker
Group=kf-worker
Slice=kfonlinejudge.slice
UMask=0077
NoNewPrivileges=yes
ExecCondition=/usr/bin/test ! -e /var/lib/kf-judge/factory/maintenance-pending
ExecStartPre=/usr/bin/test -S /var/lib/kf-judge/factory/control.sock
ExecStart=/opt/kf-judge/bin/kf-worker serve --config /etc/kf-judge/worker.json --maintained-factory
Restart=always
RestartSec=5s
TimeoutStopSec=270s

[Install]
WantedBy=multi-user.target
UNIT
install -m 0644 "$tmp/kf-worker.service" "$units/kf-worker.service"
systemctl daemon-reload
systemctl enable --now kf-sandbox-factory.service kf-worker.service
systemctl is-active --quiet kf-worker.service || die 'Worker heartbeat not confirmed'
systemctl enable --now kf-sandbox-factory-maintenance.timer
if [[ -n $ticket_file ]]; then
    if [[ $pull_enabled == true ]]; then
        echo 'Dynamic pull enabled. This node can claim jobs as soon as it is eligible in dynamic mode.'
    else
        echo 'Shadow observation only. No jobs will be claimed.'
    fi
    echo "Session heartbeat and policy confirmed. Verify diagnostic scope ($diagnostics) in the administrator snapshot."
    exit 0
fi
echo 'Judge services started. Confirm ready status and run the isolated acceptance checks for this host.'

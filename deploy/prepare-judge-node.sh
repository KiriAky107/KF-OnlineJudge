#!/usr/bin/env bash
set -euo pipefail

delegated=/sys/fs/cgroup/kfonlinejudge.slice/kf-judge-tasks
record=/var/lib/kf-judge/factory/delegation.json
# An owned delegation from this boot can survive a factory restart. In that
# case the factory performs its normal durable recovery before accepting work.
if [[ -d $delegated && ! -L $delegated && -f $record && ! -L $record ]] &&
    jq -e --arg boot "$(< /proc/sys/kernel/random/boot_id)" \
        --arg device "$(stat -c %d "$delegated")" --arg inode "$(stat -c %i "$delegated")" \
        '.schema_version == 1 and .boot_id == $boot and
         (.device | tostring) == $device and (.inode | tostring) == $inode' "$record" >/dev/null; then
    exit 0
fi
exec /usr/bin/env -i PATH=/usr/bin:/bin LC_ALL=C \
    /opt/kf-judge/bin/kf-sandbox prepare-factory --config /etc/kf-judge/runtime.json

"""Production retention must tolerate a nonempty but unreadable replacement dump."""

import os
import subprocess
from pathlib import Path


def test_failed_dump_validation_preserves_expired_backup(tmp_path):
    catalog, backups = tmp_path / "catalog", tmp_path / "backups"
    catalog.mkdir()
    previous = backups / "kf-backup-20200101T000000Z.abcdef"
    previous.mkdir(parents=True)
    (previous / "postgres.dump").write_bytes(b"old dump")
    (previous / "catalog-state.tar.gz").write_bytes(b"old catalog")
    os.utime(previous, (0, 0))

    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        "  *pg_dump*) echo truncated ;;\n"
        "  *pg_restore*) exit 42 ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    docker.chmod(0o700)
    result = subprocess.run(
        [Path(__file__).parents[2] / "deploy/ops/backup-kf.sh"],
        env={
            "PATH": f"{tmp_path}:{os.defpath}",
            "KF_CATALOG_DIR": str(catalog),
            "KF_BACKUP_DIR": str(backups),
        },
        capture_output=True,
    )
    assert result.returncode == 42
    assert [x for x in backups.iterdir() if x.is_dir()] == [previous]
    assert (previous / "postgres.dump").read_bytes() == b"old dump"
    assert (previous / "catalog-state.tar.gz").read_bytes() == b"old catalog"

"""Render the private Rust coordinator configuration inside its container."""

import json
import os
from pathlib import Path

admission = json.loads(os.environ.pop("KF_COORDINATOR_ADMISSION"))
os.umask(0o077)
config = Path("/tmp/kf-coordinator.json")
with config.open("w") as stream:
    json.dump(
        {
            "listen": "127.0.0.1:8100",
            "database_url": os.environ.pop("KF_COORDINATOR_DATABASE_URL"),
            "platform_token": os.environ.pop("KF_COORDINATOR_TOKEN"),
            "admission": admission,
            "lease_seconds": 120,
            "recovery_seconds": 5,
        },
        stream,
    )
os.execv("/usr/local/bin/kf-coordinator", ["kf-coordinator", "--config", str(config)])

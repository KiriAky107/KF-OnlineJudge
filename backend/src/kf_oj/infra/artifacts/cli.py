import argparse
import asyncio
import json
from contextlib import closing

from sqlalchemy.exc import SQLAlchemyError

from kf_oj.core.settings import Settings
from kf_oj.infra.artifacts.repository import ArtifactRepository
from kf_oj.infra.artifacts.store import ArtifactStore
from kf_oj.infra.db.session import build_engine, build_session_factory


def open_store(settings: Settings) -> ArtifactStore:
    if settings.artifact_root is None or not settings.artifact_root.is_dir():
        raise ValueError("artifact root required")
    return ArtifactStore(
        settings.artifact_root,
        max_bytes=settings.artifact_max_bytes,
        max_files=settings.artifact_max_files,
    )


async def run(settings: Settings, store: ArtifactStore, args: argparse.Namespace) -> None:
    limit, after = args.limit, args.after
    engine = build_engine(settings)
    try:
        sessions = build_session_factory(engine)
        repository = ArtifactRepository(store)
        recovered = await repository.finish_deleting(sessions, limit=limit)
        marked, cursor = await repository.collect_metadata(sessions, limit=limit, after=after)
        removed = await repository.finish_deleting(sessions, limit=limit)
        orphans, disk_cursor = await repository.collect_orphans(sessions, limit=limit, after=after)
        # Resume at the earlier boundary so neither scan skips candidates.
        cursor = min(filter(None, (cursor, disk_cursor)), default=None)
        if args.cursor_only:
            print(cursor or "complete")
        else:
            print(f"Recovered {recovered}; marked {marked}; removed {removed}; orphans {orphans}.")
            print(f"Next scan cursor: {cursor or 'complete'}")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect bounded old unreferenced artifacts")
    parser.add_argument("--limit", type=int, default=100, choices=range(1, 101))
    parser.add_argument("--after")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--usage", action="store_true", help="Report storage quotas without collection"
    )
    mode.add_argument("--cursor-only", action="store_true", help="Only print the next scan cursor")
    args = parser.parse_args()
    try:
        settings = Settings()
        with closing(open_store(settings)) as store:
            if args.usage:
                print(json.dumps(store.usage()))
            else:
                asyncio.run(run(settings, store, args))
    except (ValueError, OSError, SQLAlchemyError):
        parser.exit(1, "Artifact collection rejected; check storage and database configuration.\n")


if __name__ == "__main__":
    main()

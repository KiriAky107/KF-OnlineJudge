"""Read public projection revisions advanced by the source database transaction."""

from sqlalchemy import text


async def cache_revision(db, scope: str) -> str:
    return (
        await db.scalar(
            text("SELECT revision::text FROM public.public_cache_revisions WHERE scope = :scope"),
            {"scope": scope},
        )
        or "0"
    )


def standings_scope(contest_key: str) -> str:
    return f"contest:{contest_key}:standings"

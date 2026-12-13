"""Compatibility access to media referenced by immutable problem statements."""

from sqlalchemy import select

from .models import DiscussionImage


async def legacy_statement_image(session, digest: str) -> bytes | None:
    """Only called after the problem domain verifies the referenced version and URL."""
    return await session.scalar(
        select(DiscussionImage.data).where(DiscussionImage.digest == digest)
    )

"""Database authority operations for the local operator and authenticated site owner."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.modules.identity.passwords import USERNAME
from kf_oj.modules.identity.public import AdministrationDenied, DefaultPasswordUnavailable

AuthorityOperation = Literal["bootstrap", "grant", "revoke", "enable", "disable"]


@dataclass(frozen=True)
class AuthorityResult:
    account_id: UUID
    username: str
    enabled: bool
    is_administrator: bool
    authorization_version: int
    changed: bool


async def manage_authority(
    sessions: async_sessionmaker, username: str, operation: AuthorityOperation
) -> AuthorityResult:
    if not USERNAME.fullmatch(username) or operation not in (
        "bootstrap",
        "grant",
        "revoke",
        "enable",
        "disable",
    ):
        raise ValueError("invalid authority operation")
    try:
        async with sessions.begin() as session:
            await session.execute(text("SET LOCAL statement_timeout='5s'"))
            await session.execute(text("SET LOCAL lock_timeout='2s'"))
            # The CLI must use a dedicated, unprivileged local operator login.
            # Web/platform, import and coordinator credentials are never reused.
            safe = await session.scalar(
                text("""
                SELECT NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication
                    OR rolbypassrls)
                    AND rolcanlogin AND pg_has_role(current_user,'kf_oj_identity_operator','USAGE')
                    AND NOT pg_has_role(current_user,'kf_oj_platform','MEMBER')
                    AND NOT pg_has_role(current_user,'kf_oj_coordinator','MEMBER')
                    AND NOT pg_has_role(current_user,'kf_oj_problem_import','MEMBER')
                FROM pg_roles WHERE rolname=current_user
            """)
            )
            if not safe:
                raise ValueError("a dedicated unprivileged identity operator login is required")
            row = (
                (
                    await session.execute(
                        text(
                            "SELECT * FROM public.kf_manage_account_authority(:username,:operation)"
                        ),
                        {"username": username, "operation": operation},
                    )
                )
                .mappings()
                .one()
            )
            return AuthorityResult(**row)
    except DBAPIError as error:
        code = getattr(error.orig, "sqlstate", None)
        messages = {
            "P0002": "account not found",
            "23514": (
                "authority change rejected; preserve an enabled administrator "
                "and use explicit bootstrap"
            ),
            "40001": "concurrent authority change rejected; retry the whole operation",
            "55P03": "authority operation busy; retry later",
            "57014": "authority operation timed out; verify current state before retrying",
            "42501": "identity operator permissions unavailable",
        }
        # Never print a connection URL, SQL bind values or driver diagnostics.
        raise ValueError(messages.get(code, "authority database operation unavailable")) from None


class AccountMissing(ValueError):
    pass


class SelfLockDenied(ValueError):
    pass


async def change_authority(db, principal, target: UUID, change) -> None:
    """The database serializes the change, rechecks the actor and writes the audit row."""
    await _account_operation(
        db,
        "SELECT public.kf_edit_account(:proof,:target,:role,:disabled,:muted)",
        {"proof": principal.session_token_hash, "target": target, **change.model_dump()},
    )


async def reset_password(db, principal, target: UUID, hashed: str, ciphertext: bytes) -> None:
    applied = await _account_operation(
        db,
        "SELECT public.kf_reset_account_password(:proof,:target,:hashed,:ciphertext)",
        {
            "proof": principal.session_token_hash,
            "target": target,
            "hashed": hashed,
            "ciphertext": ciphertext,
        },
    )
    if not applied:
        raise DefaultPasswordUnavailable("default password changed; retry the reset")


async def _account_operation(db, statement: str, params: dict):
    try:
        return await db.scalar(text(statement), params)
    except DBAPIError as exc:
        code = getattr(exc.orig, "sqlstate", None)
        if code == "42501":
            raise AdministrationDenied("super administrator required") from None
        if code == "P0002":
            raise AccountMissing from None
        if code == "23514":
            raise SelfLockDenied from None
        raise

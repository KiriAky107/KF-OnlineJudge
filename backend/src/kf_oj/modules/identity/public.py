"""Only verified principals cross business module boundaries."""

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from typing import Protocol
from uuid import UUID

from kf_oj.contracts.contests import ContestAccountCredential, GenerateContestAccounts
from kf_oj.contracts.identity import AccountRole, PublicProfile


@dataclass(frozen=True)
class Principal:
    account_id: UUID
    username: str
    can_maintain_problems: bool = False
    authorization_version: int = 1
    session_token_hash: str | None = field(default=None, repr=False, compare=False)
    nickname: str | None = None
    role: AccountRole = "user"
    muted: bool = False
    avatar_id: UUID | None = None
    profile_private: bool = False
    signature: str | None = None
    email: str | None = field(default=None, repr=False)
    contest_temp_key: str | None = None
    public_notes: bool = False
    public_submissions: bool = True
    public_achievements: bool = True

    @property
    def is_administrator(self) -> bool:
        return self.role in ("admin", "super_admin")


class MaintenanceDenied(ValueError):
    pass


class ProblemMaintenancePort(Protocol):
    async def require_problem_maintenance(self, session, principal: Principal) -> None:
        """Recheck and lock live authority/session inside the caller's write transaction."""
        ...


class AuthenticationFailed(ValueError):
    pass


class EmailTaken(Exception):
    pass


class PrivateProfile(ValueError):
    pass


class UsernameTaken(ValueError):
    pass


class ReservedMaintenancePort(Protocol):
    async def require_reserved_maintenance(self, session, actor_id: UUID, epoch: int) -> None:
        """Recheck/lock an immutable accepted receipt, with no login/session secret access."""
        ...


class LoginThrottled(ValueError):
    def __init__(self, message: str, *, retry_after: int = 900):
        super().__init__(message)
        self.retry_after = retry_after


class ActiveSessionPort(Protocol):
    async def require_active_session(self, session, principal: Principal) -> bool:
        """Verify the live session and return whether its account is an administrator."""
        ...


@dataclass(frozen=True, slots=True)
class AcceptedSession:
    """A job proof derived from a live session. It cannot authenticate a browser."""

    authorization_version: int
    session_proof: str = field(repr=False)

    @classmethod
    def from_principal(cls, principal: Principal) -> "AcceptedSession":
        if principal.session_token_hash is None:
            raise AuthenticationFailed("session required to start a learning run")
        proof = sha256(principal.session_token_hash.encode("ascii")).hexdigest()
        return cls(principal.authorization_version, proof)


def accepted_session_access(owner_id: UUID, receipt: AcceptedSession) -> ActiveSessionPort:
    from kf_oj.modules.identity.service import AcceptedSessionAccess

    return AcceptedSessionAccess(owner_id, receipt)


class AdministrationDenied(ValueError):
    pass


class DefaultPasswordUnavailable(ValueError):
    pass


class AdministrationPort(ActiveSessionPort, Protocol):
    async def posting_muted(self, session, principal: Principal) -> bool:
        """Read the live posting restriction while holding the account and session locks."""
        ...

    async def require_super_admin(self, session, principal: Principal) -> None: ...

    async def require_administrator(self, session, principal: Principal) -> None:
        """Recheck and lock the administrator account and login session."""
        ...


class ContestAdministrationPort(AdministrationPort, Protocol):
    async def contest_account_ids(self, session, usernames: tuple[str, ...]) -> dict[str, UUID]: ...


class ContestAccountPort(AdministrationPort, Protocol):
    async def create_contest_accounts(
        self,
        session,
        principal: Principal,
        key: str,
        expires_at: datetime,
        body: GenerateContestAccounts,
    ) -> list[tuple[UUID, ContestAccountCredential]]: ...

    async def disable_contest_accounts(self, session, principal: Principal, key: str) -> int: ...


def contest_account_profiles():
    """Identity projection for contest records, including disabled and expired entrants."""
    from sqlalchemy import case, select

    from .models import Account

    return select(
        Account.id,
        Account.username,
        Account.nickname,
        case((Account.enabled, Account.avatar_id)).label("avatar_id"),
        Account.contest_temp_key,
    ).subquery()


def enabled_account_ids():
    from sqlalchemy import select

    from .models import Account

    return select(Account.id).where(Account.enabled)


async def enabled_account_profiles(session, accounts: set[UUID]) -> dict[UUID, PublicProfile]:
    from sqlalchemy import select

    profiles = public_accounts()
    rows = await session.execute(select(profiles).where(profiles.c.id.in_(accounts)))
    return {
        row.id: PublicProfile(username=row.username, nickname=row.nickname, avatar_id=row.avatar_id)
        for row in rows
    }


def public_accounts():
    """Public identity projection for enabled accounts."""
    from sqlalchemy import case, select

    from .models import Account

    return (
        select(
            Account.id,
            Account.username,
            Account.nickname,
            Account.avatar_id,
            case((~Account.profile_private, Account.signature)).label("signature"),
        )
        .where(Account.enabled)
        .subquery()
    )


async def submission_account_names(session, account_ids: set[UUID]) -> dict[UUID, str]:
    """Identify submitters, including disabled accounts, in authorized submission reads."""
    from sqlalchemy import select

    from .models import Account

    rows = await session.execute(
        select(Account.id, Account.username).where(Account.id.in_(account_ids))
    )
    return dict(rows.all())


def account_count():
    from sqlalchemy import func, select

    from .models import Account

    return select(func.count(Account.id)).scalar_subquery()

import asyncio
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from pydantic import SecretStr
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.contracts.identity import PublicProfile, RegisterRequest
from kf_oj.modules.identity import repository
from kf_oj.modules.identity.batch import BatchAccounts
from kf_oj.modules.identity.mail import InvalidCode, RegistrationMail
from kf_oj.modules.identity.models import Account, Session
from kf_oj.modules.identity.passwords import (
    HASHER,
    hash_password,
    validate_account,
    verify_password,
)
from kf_oj.modules.identity.public import (
    AcceptedSession,
    AdministrationDenied,
    AuthenticationFailed,
    EmailTaken,
    LoginThrottled,
    MaintenanceDenied,
    Principal,
    UsernameTaken,
    public_accounts,
)

TOKEN = re.compile(r"[0-9a-f]{64}\Z")


def token_digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class IssuedSession:
    principal: Principal
    expires_at: datetime
    token: str = field(repr=False)
    csrf_token: str = field(repr=False)


class IdentityService:
    def __init__(
        self,
        sessions: async_sessionmaker,
        *,
        lifetime_seconds: int = 43200,
        batch_password_key: SecretStr | None = None,
        smtp_key: SecretStr | None = None,
    ):
        if not 300 <= lifetime_seconds <= 86400:
            raise ValueError("invalid session lifetime")
        self.sessions = sessions
        self.batch = BatchAccounts(self, batch_password_key)
        self.mail = RegistrationMail(sessions, self, smtp_key)
        self.lifetime_seconds = lifetime_seconds
        self._hash_slots = asyncio.Semaphore(2)
        self._dummy_hash = HASHER.hash(secrets.token_hex(32))

    def _available_hash_slot(self) -> asyncio.Semaphore:
        if self._hash_slots.locked():
            raise LoginThrottled("password verification capacity exhausted")
        return self._hash_slots

    async def create_account(
        self, username: str, password: str, nickname: str | None = None
    ) -> Principal:
        async with self.sessions.begin() as db:
            return await self.create_account_in_session(db, username, password, nickname, None)

    async def create_account_in_session(self, db, username, password, nickname, email) -> Principal:
        hashed = await self._hash_account_password(username, password)
        return await self._insert_account(db, username, hashed, nickname, email)

    async def register(self, body: RegisterRequest) -> Principal:
        hashed = await self._hash_account_password(body.username, body.password.get_secret_value())
        async with self.sessions.begin() as db:
            required = await self.mail.required(db, lock=True)
            if not required or await self.mail.consume(db, body.email, body.code):
                return await self._insert_account(
                    db, body.username, hashed, body.nickname, body.email if required else None
                )
        # Leave the transaction first so an incorrect guess consumes an attempt.
        raise InvalidCode

    async def _hash_account_password(self, username: str, password: str) -> str:
        async with self._available_hash_slot():
            return await asyncio.to_thread(hash_password, username, password)

    @staticmethod
    async def _insert_account(db, username, hashed, nickname, email) -> Principal:
        account_id = await db.scalar(
            insert(Account)
            .values(
                id=uuid4(), username=username, password_hash=hashed, nickname=nickname, email=email
            )
            .on_conflict_do_nothing()
            .returning(Account.id)
        )
        if account_id is None:
            if email and await db.scalar(select(Account.id).where(Account.email == email)):
                raise EmailTaken
            raise UsernameTaken("username already taken")
        return Principal(account_id, username, nickname=nickname)

    async def public_profile(self, username: str) -> PublicProfile | None:
        profiles = public_accounts()
        async with self.sessions() as db:
            row = (
                (
                    await db.execute(
                        select(profiles.c.username, profiles.c.nickname).where(
                            profiles.c.username == username
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
            return PublicProfile.model_validate(row) if row is not None else None

    async def set_nickname(self, principal: Principal, nickname: str | None) -> Principal:
        async with self.sessions.begin() as db:
            # The account update takes the authority guard and account locks in trigger order.
            # A revoked session rolls back the change in this same transaction.
            await db.execute(
                update(Account).where(Account.id == principal.account_id).values(nickname=nickname)
            )
            await self.require_active_session(db, principal)
            return replace(principal, nickname=nickname)

    async def disable_account(self, username: str) -> bool:
        async with self.sessions.begin() as session:
            account = await repository.account_by_username(session, username)
            if account is None:
                return False
            account.enabled = False
            await session.execute(
                update(Session)
                .where(Session.account_id == account.id)
                .values(revoked_at=func.now())
            )
            return True

    async def login(self, username: str, password: str, *, peer: str) -> IssuedSession:
        validate_account(username, password)
        if not peer or len(peer) > 128:
            raise AuthenticationFailed("invalid login context")
        async with self._available_hash_slot():
            async with self.sessions.begin() as session:
                now = await session.scalar(select(func.now()))
                assert now is not None
                await repository.prune_throttles(session, now)
                # Direct peer only; caller must never substitute forwarded client headers.
                bucket = hashlib.sha256(peer.encode("utf-8")).hexdigest()
                await repository.check_throttle_capacity(session, bucket)
                await repository.consume_login_budget(
                    session, bucket, now, now + timedelta(minutes=15)
                )
            async with self.sessions() as session:
                account = await repository.account_by_username(session, username)
                hashed = account.password_hash if account is not None else self._dummy_hash
            correct = await asyncio.to_thread(verify_password, hashed, password)
            if not correct or account is None or not account.enabled:
                raise AuthenticationFailed("invalid credentials")
            token, csrf = secrets.token_hex(32), secrets.token_hex(32)
            async with self.sessions.begin() as session:
                # Serialize with disabling the account and concurrent logins before issuing.
                account = await session.scalar(
                    select(Account).where(Account.id == account.id).with_for_update()
                )
                if account is None or not account.enabled:
                    raise AuthenticationFailed("invalid credentials")
                now = await session.scalar(select(func.now()))
                expires = now + timedelta(seconds=self.lifetime_seconds)
                await repository.prune_sessions(session, account.id)
                session.add(
                    Session(
                        token_hash=token_digest(token),
                        account_id=account.id,
                        csrf_hash=token_digest(csrf),
                        expires_at=expires,
                    )
                )
                principal = self._principal(account, token_digest(token))
            return IssuedSession(principal, expires, token, csrf)

    async def authenticate(self, token: str | None, *, csrf_token: str | None = None) -> Principal:
        if token is None or not TOKEN.fullmatch(token):
            raise AuthenticationFailed("invalid session")
        async with self.sessions() as session:
            row = await repository.current_session(session, token_digest(token))
            if row is None:
                raise AuthenticationFailed("invalid session")
            record, account = row
            if csrf_token is not None:
                if not TOKEN.fullmatch(csrf_token) or not hmac.compare_digest(
                    record.csrf_hash, token_digest(csrf_token)
                ):
                    raise AuthenticationFailed("invalid request token")
            return self._principal(account, record.token_hash)

    @staticmethod
    def _principal(account: Account, session_token_hash: str) -> Principal:
        return Principal(
            account.id,
            account.username,
            account.is_administrator,
            account.authorization_version,
            session_token_hash,
            nickname=account.nickname,
        )

    async def require_problem_maintenance(self, session, principal: Principal) -> None:
        if not session.in_transaction():
            raise ValueError("maintenance authorization requires an active write transaction")
        try:
            await self.require_administrator(session, principal)
        except AdministrationDenied:
            raise MaintenanceDenied("problem maintenance required") from None

    async def require_administrator(self, session, principal: Principal) -> None:
        if not session.in_transaction():
            raise ValueError("administrator authorization requires an active transaction")
        if (
            not principal.can_maintain_problems
            or principal.session_token_hash is None
            or not TOKEN.fullmatch(principal.session_token_hash)
        ):
            raise AdministrationDenied("administrator required")
        # Account first, then session: authority changes use that same lock order.
        # SHARE locks last until the caller commits/rolls back; a stale principal,
        # explicit logout, revocation or expired session cannot authorize a write.
        account = await repository.lock_authority(session, principal.account_id)
        if (
            account is None
            or not account.enabled
            or not account.is_administrator
            or account.authorization_version != principal.authorization_version
        ):
            raise AdministrationDenied("administrator required")
        row = await repository.current_session(
            session, principal.session_token_hash, lock_session=True
        )
        if row is None or row[1].id != account.id:
            raise AdministrationDenied("administrator required")

    async def contest_account_ids(self, session, usernames: tuple[str, ...]) -> dict[str, UUID]:
        rows = await session.execute(
            select(Account.username, Account.id).where(Account.username.in_(usernames))
        )
        return dict(rows.all())

    async def require_active_session(self, session, principal: Principal) -> bool:
        if not session.in_transaction():
            raise ValueError("session authorization requires an active transaction")
        token_hash = principal.session_token_hash
        if token_hash is None or not TOKEN.fullmatch(token_hash):
            raise AuthenticationFailed("invalid session")
        account = await repository.lock_authority(session, principal.account_id)
        if (
            account is None
            or not account.enabled
            or account.authorization_version != principal.authorization_version
        ):
            raise AuthenticationFailed("invalid session")
        row = await repository.current_session(session, token_hash, lock_session=True)
        if row is None or row[1].id != account.id:
            raise AuthenticationFailed("invalid session")
        return account.is_administrator

    async def logout(self, token: str, csrf_token: str) -> None:
        await self.authenticate(token, csrf_token=csrf_token)
        async with self.sessions.begin() as session:
            await repository.revoke(session, token_digest(token))


class ReservedMaintenance:
    """Import worker uses only the fixed, narrow SQL authority port."""

    async def require_reserved_maintenance(self, session, actor_id, epoch):
        if not session.in_transaction() or type(epoch) is not int or epoch < 1:
            raise MaintenanceDenied("invalid maintenance receipt")
        try:
            await session.execute(
                text("SELECT public.kf_lock_reserved_maintenance(:actor,:epoch)"),
                {"actor": actor_id, "epoch": epoch},
            )
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) == "42501":
                raise MaintenanceDenied("problem maintenance revoked") from None
            raise


class AcceptedSessionAccess:
    """Verify a queued job's proof without reading the browser session secret."""

    def __init__(self, owner_id: UUID, receipt: AcceptedSession) -> None:
        self._owner_id = owner_id
        self._receipt = receipt

    async def require_active_session(self, session, principal: Principal) -> bool:
        if not session.in_transaction():
            raise ValueError("job authorization requires an active transaction")
        if (
            principal.account_id != self._owner_id
            or principal.authorization_version != self._receipt.authorization_version
        ):
            raise AuthenticationFailed("learning authorization unavailable")
        administrator = await session.scalar(
            text("SELECT public.kf_agent_session_administrator(:owner, :epoch, :proof)"),
            {
                "owner": self._owner_id,
                "epoch": self._receipt.authorization_version,
                "proof": self._receipt.session_proof,
            },
        )
        if administrator is None:
            raise AuthenticationFailed("learning authorization unavailable")
        return administrator

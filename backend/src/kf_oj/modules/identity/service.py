import asyncio
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from pydantic import SecretStr
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from kf_oj.contracts.contests import ContestAccountCredential, GenerateContestAccounts
from kf_oj.contracts.identity import (
    AccountRole,
    BindEmail,
    ChangeAuthority,
    ChangePassword,
    ManagedAccount,
    ManagedAccounts,
    ProfileSectionVisibility,
    PublicRegistration,
    RegisterRequest,
    RegistrationPolicy,
)
from kf_oj.contracts.profiles import ProfileIdentity
from kf_oj.contracts.site import SiteBranding, SiteImageKind, SiteSettings
from kf_oj.infra.redis import RedisServices
from kf_oj.modules.identity import repository
from kf_oj.modules.identity.authority import (
    AccountMissing,
    SelfLockDenied,
    change_authority,
    reset_password,
)
from kf_oj.modules.identity.avatars import normalize_avatar
from kf_oj.modules.identity.batch import BatchAccounts
from kf_oj.modules.identity.mail import EXPIRES_MINUTES, InvalidCode, MailLimited, RegistrationMail
from kf_oj.modules.identity.models import Account, RegistrationSettings, Session, SiteBrandImage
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
    PrivateProfile,
    UsernameTaken,
)
from kf_oj.modules.identity.site_images import normalize_site_image

TOKEN = re.compile(r"[0-9a-f]{64}\Z")


def token_digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class IssuedSession:
    principal: Principal
    expires_at: datetime
    token: str = field(repr=False)
    csrf_token: str = field(repr=False)


class RegistrationDisabled(Exception):
    pass


class EmailRequired(Exception):
    pass


class IncorrectPassword(Exception):
    pass


class IdentityService:
    def __init__(
        self,
        sessions: async_sessionmaker,
        *,
        lifetime_seconds: int = 43200,
        batch_password_key: SecretStr | None = None,
        smtp_key: SecretStr | None = None,
        public_registration_enabled: bool = False,
        redis: RedisServices | None = None,
    ):
        self.redis = redis
        if not 300 <= lifetime_seconds <= 86400:
            raise ValueError("invalid session lifetime")
        self.sessions = sessions
        self.batch = BatchAccounts(self, batch_password_key)
        self.mail = RegistrationMail(sessions, self, smtp_key)
        self.public_registration_enabled = public_registration_enabled
        self.lifetime_seconds = lifetime_seconds
        self._hash_slots = asyncio.Semaphore(2)
        self._dummy_hash = HASHER.hash(secrets.token_hex(32))

    def _available_hash_slot(self) -> asyncio.Semaphore:
        if self._hash_slots.locked():
            raise LoginThrottled("password verification capacity exhausted", retry_after=1)
        return self._hash_slots

    async def create_account(
        self, username: str, password: str, nickname: str | None = None
    ) -> Principal:
        async with self.sessions.begin() as db:
            return await self.create_account_in_session(db, username, password, nickname, None)

    async def create_account_in_session(self, db, username, password, nickname, email) -> Principal:
        hashed = await self._hash_account_password(username, password)
        return await self._insert_account(db, username, hashed, nickname, email)

    async def create_contest_accounts(
        self,
        db,
        principal: Principal,
        key: str,
        expires_at: datetime,
        body: GenerateContestAccounts,
    ) -> list[tuple[UUID, ContestAccountCredential]]:
        if not principal.is_administrator:
            raise AdministrationDenied("administrator required")
        default = None
        if body.password_strategy == "default":
            _, default = await self.batch.password_for_reset(db)
        credentials = []
        rows = []
        for number in range(body.start, body.start + body.count):
            username = body.username(number)
            password = default if default is not None else "K" + secrets.token_urlsafe(18)
            password_hash = await self._hash_account_password(username, password)
            rows.append(
                {
                    "id": uuid4(),
                    "username": username,
                    "password_hash": password_hash,
                    "contest_temp_key": key,
                    "expires_at": expires_at,
                }
            )
            credentials.append(
                ContestAccountCredential(username=username, initial_password=password)
            )
        created = dict(
            (
                await db.execute(
                    insert(Account)
                    .values(rows)
                    .on_conflict_do_nothing()
                    .returning(Account.username, Account.id)
                )
            ).all()
        )
        if len(created) != len(rows):
            raise UsernameTaken("username already taken")
        # The insert takes the identity authority guard before the administrator row lock.
        await self.require_administrator(db, principal)
        return [(created[item.username], item) for item in credentials]

    async def disable_contest_accounts(self, db, principal: Principal, key: str) -> int:
        try:
            return await db.scalar(
                text("SELECT public.kf_disable_contest_accounts(:proof, :key)"),
                {"proof": principal.session_token_hash, "key": key},
            )
        except DBAPIError as error:
            if error.orig.sqlstate != "42501":
                raise
            raise AdministrationDenied("administrator required") from None

    def _registration_enabled(self, row: RegistrationSettings) -> bool:
        return self.public_registration_enabled if row.enabled is None else row.enabled

    async def _require_registration(self, db) -> None:
        row = await db.get(RegistrationSettings, 1, with_for_update={"read": True})
        if not self._registration_enabled(row):
            raise RegistrationDisabled

    async def registration_policy(self) -> RegistrationPolicy:
        async def load(db):
            enabled = self._registration_enabled(await db.get(RegistrationSettings, 1))
            return RegistrationPolicy(
                enabled=enabled,
                email_verification_required=enabled and await self.mail.required(db),
            )

        if self.redis is None:
            async with self.sessions() as db:
                return await load(db)
        return await self.redis.public_value(
            self.sessions,
            "site:registration",
            RegistrationPolicy,
            load,
            ttl=60,
            variant=str(self.public_registration_enabled),
        )

    async def admin_registration(
        self, principal: Principal, body: PublicRegistration | None = None
    ) -> PublicRegistration:
        async with self.sessions.begin() as db:
            await self.require_super_admin(db, principal)
            row = await db.get(RegistrationSettings, 1, with_for_update=body is not None)
            if body is not None:
                row.enabled = body.enabled
            return PublicRegistration(enabled=self._registration_enabled(row))

    async def site_branding(self) -> SiteBranding:
        async def load(db):
            row = await db.get(RegistrationSettings, 1)
            return await self._site_branding(db, row)

        if self.redis is None:
            async with self.sessions() as db:
                return await load(db)
        return await self.redis.public_value(
            self.sessions,
            "site:branding",
            SiteBranding,
            load,
            ttl=60,
            variant=str(self.public_registration_enabled),
        )

    async def site_settings(
        self, principal: Principal, body: SiteSettings | None = None
    ) -> SiteBranding:
        async with self.sessions.begin() as db:
            await self.require_super_admin(db, principal)
            row = await db.get(RegistrationSettings, 1, with_for_update=body is not None)
            if body is not None:
                row.enabled = body.public_registration_enabled
                fields = body.model_dump(
                    mode="json", exclude_unset=True, exclude={"public_registration_enabled"}
                )
                for name, value in fields.items():
                    setattr(row, name, value)
            return await self._site_branding(db, row)

    async def _site_branding(self, db, row: RegistrationSettings) -> SiteBranding:
        images = await db.execute(select(SiteBrandImage.kind, SiteBrandImage.digest))
        urls = {kind: f"/api/v1/site/branding/{kind}/{digest}" for kind, digest in images}
        return SiteBranding(
            site_name=row.site_name,
            site_subtitle=row.site_subtitle,
            footer_copyright=row.footer_copyright,
            icp_number=row.icp_number,
            police_filing_number=row.police_filing_number,
            police_filing_url=row.police_filing_url,
            footer_note=row.footer_note,
            default_locale=row.default_locale,
            public_registration_enabled=self._registration_enabled(row),
            logo_url=urls.get("logo"),
            favicon_url=urls.get("favicon"),
        )

    async def set_site_image(
        self, principal: Principal, kind: SiteImageKind, upload: tuple[str, bytes] | None = None
    ) -> SiteBranding:
        async with self.sessions.begin() as db:
            await self.require_super_admin(db, principal)
            row = await db.get(RegistrationSettings, 1, with_for_update=True)
            if upload is None:
                await db.execute(delete(SiteBrandImage).where(SiteBrandImage.kind == kind))
            else:
                media_type, content = await asyncio.to_thread(normalize_site_image, kind, *upload)
                fields = {
                    "digest": hashlib.sha256(content).hexdigest(),
                    "media_type": media_type,
                    "content": content,
                }
                await db.execute(
                    insert(SiteBrandImage)
                    .values(kind=kind, **fields)
                    .on_conflict_do_update(index_elements=[SiteBrandImage.kind], set_=fields)
                )
            return await self._site_branding(db, row)

    async def site_image(self, kind: SiteImageKind, digest: str) -> tuple[str, bytes] | None:
        async with self.sessions() as db:
            result = await db.execute(
                select(SiteBrandImage.media_type, SiteBrandImage.content).where(
                    SiteBrandImage.kind == kind, SiteBrandImage.digest == digest
                )
            )
            return result.tuples().one_or_none()

    async def send_registration_code(self, email: str, peer: str) -> None:
        await self._limit_mail(peer)
        async with self.sessions.begin() as db:
            await self._require_registration(db)
            mail = await self.mail.reserve(db, email, peer)
        await self.mail.send(mail)

    async def register(self, body: RegisterRequest) -> Principal:
        async with self.sessions.begin() as db:
            await self._require_registration(db)
            required = await self.mail.required(db, lock=True)
            if not required or await self.mail.consume(db, body.email, body.code):
                hashed = await self._hash_account_password(
                    body.username, body.password.get_secret_value()
                )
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
                id=uuid4(),
                username=username,
                password_hash=hashed,
                nickname=nickname,
                email=email,
            )
            .on_conflict_do_nothing()
            .returning(Account.id)
        )
        if account_id is None:
            if email and await db.scalar(select(Account.id).where(Account.email == email)):
                raise EmailTaken
            raise UsernameTaken("username already taken")
        return Principal(account_id, username, nickname=nickname, email=email)

    @staticmethod
    async def public_profile(
        db, username: str, viewer: Principal | None
    ) -> tuple[UUID, ProfileIdentity] | None:
        row = (
            (
                await db.execute(
                    select(
                        Account.id,
                        Account.username,
                        Account.nickname,
                        Account.signature,
                        Account.avatar_id,
                        Account.profile_private,
                        Account.public_notes,
                        Account.public_submissions,
                        Account.public_achievements,
                    )
                    .where(Account.username == username, Account.enabled)
                    .with_for_update(read=True)
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return None
        if row.profile_private and (viewer is None or viewer.account_id != row.id):
            raise PrivateProfile
        return row.id, ProfileIdentity(**{name: row[name] for name in ProfileIdentity.model_fields})

    async def avatar(self, avatar_id: UUID) -> bytes | None:
        async with self.sessions() as db:
            return await db.scalar(
                select(Account.avatar_data).where(Account.enabled, Account.avatar_id == avatar_id)
            )

    async def set_avatar(self, principal: Principal, content: bytes, media_type: str) -> Principal:
        data = await asyncio.to_thread(normalize_avatar, content, media_type)
        avatar_id = uuid4()
        async with self.sessions.begin() as db:
            await db.execute(
                update(Account)
                .where(Account.id == principal.account_id)
                .values(avatar_id=avatar_id, avatar_data=data)
            )
            await self.require_active_session(db, principal)
        return replace(principal, avatar_id=avatar_id)

    async def set_privacy(self, principal: Principal, private: bool) -> Principal:
        async with self.sessions.begin() as db:
            await db.execute(
                update(Account)
                .where(Account.id == principal.account_id)
                .values(profile_private=private)
            )
            await self.require_active_session(db, principal)
        return replace(principal, profile_private=private)

    async def set_section_visibility(
        self, principal: Principal, settings: ProfileSectionVisibility
    ) -> Principal:
        async with self.sessions.begin() as db:
            account = await self._active_account(db, principal, write=True)
            for name, value in settings.model_dump(exclude_unset=True).items():
                setattr(account, name, value)
            return self._principal(account, principal.session_token_hash)

    async def set_signature(self, principal: Principal, signature: str | None) -> Principal:
        async with self.sessions.begin() as db:
            account = await self._active_account(db, principal, write=True)
            account.signature = signature
        return replace(principal, signature=signature)

    async def email_verification_required(self) -> bool:
        async with self.sessions() as db:
            return await self.mail.required(db)

    async def send_account_code(
        self, principal: Principal, peer: str, *, purpose: str, email: str | None = None
    ) -> None:
        await self._limit_mail(peer)
        async with self.sessions.begin() as db:
            account = await self._active_account(db, principal)
            recipient = email if purpose == "email" else account.email
            if recipient is None:
                raise EmailRequired
            mail = await self.mail.reserve(db, recipient, peer, f"{purpose}:{account.id}")
        await self.mail.send(mail)

    async def _limit_mail(self, peer: str) -> None:
        if self.redis is not None:
            delay = await self.redis.retry_after(
                "verification-mail", peer, limit=10, seconds=EXPIRES_MINUTES * 60
            )
            if delay:
                raise MailLimited(delay)

    @staticmethod
    async def _check_password(account: Account, password: SecretStr | None) -> None:
        if password is None or not await asyncio.to_thread(
            verify_password, account.password_hash, password.get_secret_value()
        ):
            raise IncorrectPassword

    async def bind_email(self, principal: Principal, body: BindEmail) -> Principal:
        try:
            async with self._available_hash_slot(), self.sessions.begin() as db:
                account = await self._active_account(db, principal, write=True)
                await self._check_password(account, body.current_password)
                required = await self.mail.required(db, lock=True)
                if not required or await self.mail.consume(
                    db, body.email, body.code, f"email:{account.id}"
                ):
                    if account.email != body.email:
                        account.email = body.email
                        await self.mail.invalidate(db, f"password:{account.id}")
                    return replace(principal, email=body.email)
        except IntegrityError as error:
            if error.orig.sqlstate != "23505":
                raise
            raise EmailTaken from None
        raise InvalidCode

    async def change_password(self, principal: Principal, body: ChangePassword) -> IssuedSession:
        async with self._available_hash_slot(), self.sessions.begin() as db:
            account = await self._active_account(db, principal, write=True)
            if await self.mail.required(db, lock=True):
                if account.email is None:
                    raise EmailRequired
                verified = await self.mail.consume(
                    db, account.email, body.code, f"password:{account.id}"
                )
            else:
                await self._check_password(account, body.old_password)
                verified = True
            if verified:
                account.password_hash = await asyncio.to_thread(
                    hash_password, principal.username, body.new_password.get_secret_value()
                )
                await db.execute(
                    update(Session)
                    .where(Session.account_id == account.id, Session.revoked_at.is_(None))
                    .values(revoked_at=func.now())
                )
                return await self._issue_session(db, account)
        raise InvalidCode

    @staticmethod
    def _account_rows():
        return select(
            Account.id,
            Account.username,
            Account.nickname,
            Account.email,
            Account.avatar_id,
            Account.role,
            (~Account.enabled).label("disabled"),
            Account.muted,
            Account.contest_temp_key,
        )

    async def accounts(
        self, principal: Principal, search: str, role: AccountRole | None, offset: int, limit: int
    ) -> ManagedAccounts:
        query = self._account_rows()
        if search:
            query = query.where(
                Account.username.icontains(search, autoescape=True)
                | Account.nickname.icontains(search, autoescape=True)
                | Account.email.icontains(search, autoescape=True)
            )
        if role:
            query = query.where(Account.role == role)
        async with self.sessions.begin() as db:
            await self.require_administrator(db, principal)
            rows = (
                (await db.execute(query.order_by(Account.username).offset(offset).limit(limit + 1)))
                .mappings()
                .all()
            )
            return ManagedAccounts(
                items=tuple(ManagedAccount.model_validate(row) for row in rows[:limit]),
                next_offset=offset + limit if len(rows) > limit else None,
            )

    async def edit_account(
        self, principal: Principal, target: UUID, change: ChangeAuthority
    ) -> ManagedAccount:
        async with self.sessions.begin() as db:
            await change_authority(db, principal, target, change)
            row = (
                (await db.execute(self._account_rows().where(Account.id == target)))
                .mappings()
                .one()
            )
            return ManagedAccount.model_validate(row)

    async def reset_default_password(self, principal: Principal, target: UUID) -> None:
        if principal.role != "super_admin":
            raise AdministrationDenied("super administrator required")
        if principal.account_id == target:
            raise SelfLockDenied
        async with self.sessions.begin() as db:
            username = await db.scalar(select(Account.username).where(Account.id == target))
            if username is None:
                raise AccountMissing
            ciphertext, password = await self.batch.password_for_reset(db)
            hashed = await self._hash_account_password(username, password)
            await reset_password(db, principal, target, hashed, ciphertext)

    async def set_nickname(self, principal: Principal, nickname: str | None) -> Principal:
        async with self.sessions.begin() as db:
            # The account update takes the authority guard and account locks in trigger order.
            # A revoked session rolls back the change in this same transaction.
            await db.execute(
                update(Account).where(Account.id == principal.account_id).values(nickname=nickname)
            )
            await self.require_active_session(db, principal)
            return replace(principal, nickname=nickname)

    async def login(self, username: str, password: str, *, peer: str) -> IssuedSession:
        validate_account(username, password)
        if not peer or len(peer) > 128:
            raise AuthenticationFailed("invalid login context")
        if self.redis is not None:
            delay = await self.redis.retry_after("login-network", peer, limit=600, seconds=60)
            if delay:
                raise LoginThrottled("login network budget exhausted", retry_after=delay)
        async with self._available_hash_slot():
            # Canonical usernames share one failure budget across all direct peers.
            bucket = hashlib.sha256(f"login:{username}".encode()).hexdigest()
            async with self.sessions() as session:
                await repository.check_login_budget(session, bucket)
                account = await repository.account_by_username(session, username)
                hashed = account.password_hash if account is not None else self._dummy_hash
            correct = await asyncio.to_thread(verify_password, hashed, password)
            if not correct or account is None or not account.enabled:
                # Commit failures independently. The locked upsert also checks concurrent failures.
                async with self.sessions.begin() as session:
                    now = await session.scalar(select(func.now()))
                    await repository.prune_throttles(session, now)
                    await repository.check_throttle_capacity(session, bucket)
                    await repository.consume_login_budget(
                        session, bucket, now, now + timedelta(minutes=15)
                    )
                raise AuthenticationFailed("invalid credentials")
            async with self.sessions.begin() as session:
                # Serialize with disabling the account and concurrent logins before issuing.
                account = await session.scalar(
                    select(Account).where(Account.id == account.id).with_for_update()
                )
                if account is None or not account.enabled or account.password_hash != hashed:
                    raise AuthenticationFailed("invalid credentials")
                return await self._issue_session(session, account)

    async def _issue_session(self, session, account: Account) -> IssuedSession:
        token, csrf = secrets.token_hex(32), secrets.token_hex(32)
        now = await session.scalar(select(func.clock_timestamp()))
        expires = now + timedelta(seconds=self.lifetime_seconds)
        if account.expires_at is not None:
            if account.expires_at <= now:
                raise AuthenticationFailed("invalid credentials")
            expires = min(expires, account.expires_at)
        await repository.prune_sessions(session, account.id)
        digest = token_digest(token)
        session.add(
            Session(
                token_hash=digest,
                account_id=account.id,
                csrf_hash=token_digest(csrf),
                expires_at=expires,
            )
        )
        return IssuedSession(self._principal(account, digest), expires, token, csrf)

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
    def _principal(account: Account, session_token_hash: str | None) -> Principal:
        return Principal(
            account.id,
            account.username,
            account.role != "user",
            account.authorization_version,
            session_token_hash,
            nickname=account.nickname,
            role=account.role,
            muted=account.muted,
            avatar_id=account.avatar_id,
            profile_private=account.profile_private,
            public_notes=account.public_notes,
            public_submissions=account.public_submissions,
            public_achievements=account.public_achievements,
            signature=account.signature,
            email=account.email,
            contest_temp_key=account.contest_temp_key,
        )

    async def require_problem_maintenance(self, session, principal: Principal) -> None:
        try:
            await self.require_active_session(session, principal)
        except AuthenticationFailed:
            raise MaintenanceDenied("problem maintenance required") from None
        if principal.role == "user":
            raise MaintenanceDenied("problem maintenance required")

    async def require_administrator(self, session, principal: Principal) -> None:
        try:
            administrator = await self.require_active_session(session, principal)
        except AuthenticationFailed:
            raise AdministrationDenied("administrator required") from None
        if not administrator:
            raise AdministrationDenied("administrator required")

    async def require_super_admin(self, session, principal: Principal) -> None:
        await self.require_administrator(session, principal)
        if principal.role != "super_admin":
            raise AdministrationDenied("super administrator required")

    async def contest_account_ids(self, session, usernames: tuple[str, ...]) -> dict[str, UUID]:
        rows = await session.execute(
            select(Account.username, Account.id).where(Account.username.in_(usernames))
        )
        return dict(rows.all())

    async def require_active_session(self, session, principal: Principal) -> bool:
        return (await self._active_account(session, principal)).is_administrator

    async def posting_muted(self, session, principal: Principal) -> bool:
        return (await self._active_account(session, principal)).muted

    async def _active_account(
        self, session, principal: Principal, *, write: bool = False
    ) -> Account:
        if not session.in_transaction():
            raise ValueError("session authorization requires an active transaction")
        token_hash = principal.session_token_hash
        if token_hash is None or not TOKEN.fullmatch(token_hash):
            raise AuthenticationFailed("invalid session")
        account = await repository.lock_authority(session, principal.account_id, write=write)
        if (
            account is None
            or not account.enabled
            or account.role != principal.role
            or account.authorization_version != principal.authorization_version
        ):
            raise AuthenticationFailed("invalid session")
        row = await repository.current_session(session, token_hash, lock_session=True)
        if row is None or row[1].id != account.id:
            raise AuthenticationFailed("invalid session")
        return account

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

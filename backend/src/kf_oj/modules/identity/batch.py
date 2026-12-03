"""Administrator batch provisioning within the identity transaction boundary."""

import csv
import secrets
from typing import TYPE_CHECKING

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from kf_oj.contracts.batch_accounts import (
    MAX_ACCOUNTS,
    AccountRow,
    BatchPasswordDetail,
    BatchPasswordStatus,
    GenerateAccounts,
    GeneratedAccountRow,
    ImportAccounts,
    ImportedAccount,
    SetBatchPassword,
)
from kf_oj.modules.identity.models import BatchSettings
from kf_oj.modules.identity.public import (
    DefaultPasswordUnavailable,
    EmailTaken,
    Principal,
    UsernameTaken,
)

if TYPE_CHECKING:
    from kf_oj.modules.identity.service import IdentityService


class BatchInputError(ValueError):
    pass


class BatchKeyUnavailable(Exception):
    pass


def parse_import(text: str):
    lines = [(n, s) for n, s in enumerate(text.lstrip("\ufeff").split("\n"), 1) if s.strip()]
    if not 2 <= len(lines) <= MAX_ACCOUNTS + 1:
        raise BatchInputError("expected 1 to 100 account records")
    try:
        header = next(csv.reader([lines[0][1]], strict=True))
    except csv.Error:
        header = []
    if (
        "username" not in header
        or len(set(header)) != len(header)
        or set(header) - ImportedAccount.model_fields.keys()
    ):
        raise BatchInputError("invalid account CSV header")
    for number, line in lines[1:]:
        try:
            cells = next(csv.reader([line], strict=True))
        except csv.Error:
            yield number, AccountRow(row=number, status="error", reason="invalid_csv")
            continue
        if len(cells) > len(header):
            yield number, AccountRow(row=number, status="error", reason="invalid_columns")
            continue
        values = {key: value for key, value in zip(header, cells, strict=False) if value}
        try:
            account = ImportedAccount.model_validate(values)
        except ValidationError as exc:
            field = exc.errors(include_input=False)[0]["loc"][0]
            yield number, AccountRow(row=number, status="error", reason=f"invalid_{field}")
        else:
            yield number, account


class BatchAccounts:
    def __init__(self, identity: "IdentityService", key: SecretStr | None):
        self.identity = identity
        self.key = key

    def _cipher(self):
        if self.key:
            try:
                return Fernet(self.key.get_secret_value().encode())
            except ValueError:
                pass
        raise BatchKeyUnavailable

    def _decrypt(self, ciphertext: bytes) -> str:
        try:
            return self._cipher().decrypt(ciphertext).decode()
        except InvalidToken:
            raise BatchKeyUnavailable from None

    async def settings(self, principal: Principal, body: SetBatchPassword | None = None):
        async with self.identity.sessions.begin() as db:
            await self.identity.require_super_admin(db, principal)
            settings = await db.get(BatchSettings, 1, with_for_update=body is not None)
            if body:
                settings.password_ciphertext = self._cipher().encrypt(
                    body.password.get_secret_value().encode()
                )
                return BatchPasswordStatus(configured=True)
            ciphertext = settings.password_ciphertext
            return BatchPasswordDetail(
                configured=ciphertext is not None,
                password=self._decrypt(ciphertext) if ciphertext is not None else None,
            )

    async def password_for_reset(self, db) -> tuple[bytes, str]:
        ciphertext = await db.scalar(select(BatchSettings.password_ciphertext))
        if ciphertext is None:
            raise DefaultPasswordUnavailable("default password is not configured")
        return ciphertext, self._decrypt(ciphertext)

    async def _create(self, db, number, account, password):
        username = account.username
        try:
            await self.identity.create_account_in_session(
                db, username, password, account.nickname, account.email
            )
        except UsernameTaken:
            return AccountRow(
                row=number, username=username, status="skipped", reason="username_taken"
            )
        except EmailTaken:
            return AccountRow(row=number, username=username, status="skipped", reason="email_taken")
        return AccountRow(row=number, username=username, status="created")

    async def import_csv(self, principal: Principal, body: ImportAccounts) -> list[AccountRow]:
        async with self.identity.sessions.begin() as db:
            await self.identity.require_administrator(db, principal)
            settings = await db.get(BatchSettings, 1)
            rows = []
            default = None
            for number, account in parse_import(body.csv_text.get_secret_value()):
                if isinstance(account, AccountRow):
                    rows.append(account)
                    continue
                if not account.password and not settings.password_ciphertext:
                    rows.append(
                        AccountRow(
                            row=number,
                            username=account.username,
                            status="error",
                            reason="missing_default",
                        )
                    )
                elif body.preview:
                    rows.append(AccountRow(row=number, username=account.username, status="ready"))
                else:
                    if not account.password and default is None:
                        default = self._decrypt(settings.password_ciphertext)
                    password = account.password.get_secret_value() if account.password else default
                    rows.append(await self._create(db, number, account, password))
            return rows

    async def generate(
        self, principal: Principal, body: GenerateAccounts
    ) -> list[GeneratedAccountRow]:
        async with self.identity.sessions.begin() as db:
            await self.identity.require_administrator(db, principal)
            default = None
            if body.password_strategy == "default":
                ciphertext = await db.scalar(select(BatchSettings.password_ciphertext))
                if not ciphertext:
                    raise BatchInputError("batch default password required")
                default = self._decrypt(ciphertext)
            rows = []
            for number in range(body.start, body.end + 1):
                account = ImportedAccount(username=body.username(number))
                # An alphabetic first character also makes the exported CSV cell plain text.
                password = default if default is not None else "K" + secrets.token_urlsafe(18)
                row = await self._create(db, number, account, password)
                rows.append(
                    GeneratedAccountRow(
                        **row.model_dump(),
                        initial_password=password
                        if default is None and row.status == "created"
                        else None,
                    )
                )
            return rows

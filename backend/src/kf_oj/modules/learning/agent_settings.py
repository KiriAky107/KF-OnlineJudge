from typing import get_args
from uuid import UUID, uuid4

from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kf_oj.contracts.agent_settings import (
    AgentSettings,
    BuiltinMcpPolicy,
    McpConnection,
    McpCredential,
    McpProbe,
    McpServerView,
    SaveMcpServer,
    TestMcpServer,
)
from kf_oj.contracts.learning_model import ReviewResourceName
from kf_oj.core.secret_cipher import SecretCipher
from kf_oj.infra.mcp_probe import probe_mcp
from kf_oj.infra.model_endpoint import validate_endpoint
from kf_oj.modules.identity.public import AdministrationPort, Principal
from kf_oj.modules.learning.agent_settings_models import AgentSettingsRow, McpServerRow

_BUILTINS = get_args(ReviewResourceName)


class McpServerUnavailable(LookupError):
    pass


class McpTokenReplacementRequired(ValueError):
    pass


async def load_agent_settings(db: AsyncSession) -> AgentSettings:
    row = await db.get(AgentSettingsRow, 1)
    return _policy(row)


def _policy(row: AgentSettingsRow) -> AgentSettings:
    tools = {
        name: BuiltinMcpPolicy.model_validate(row.policy.get("builtin_tools", {}).get(name, {}))
        for name in _BUILTINS
    }
    return AgentSettings.model_validate({**row.policy, "builtin_tools": tools})


def _server_view(row: McpServerRow) -> McpServerView:
    return McpServerView(
        id=row.id,
        name=row.name,
        transport=row.transport,
        endpoint=row.endpoint,
        enabled=row.enabled,
        allowed_tools=row.allowed_tools,
        timeout_seconds=row.timeout_seconds,
        has_bearer_token=row.bearer_token_ciphertext is not None,
    )


def _check_saved_destination(row: McpServerRow, body: McpConnection, action: McpCredential) -> None:
    if (
        row.bearer_token_ciphertext is not None
        and action.bearer_token is None
        and not action.clear_bearer_token
        and (row.endpoint != body.endpoint or row.transport != body.transport)
    ):
        raise McpTokenReplacementRequired


class AgentSettingsService:
    def __init__(self, sessions, cipher: SecretCipher):
        self._sessions = sessions
        self._cipher = cipher

    async def policy(
        self,
        administration: AdministrationPort,
        principal: Principal,
        body: AgentSettings | None = None,
    ) -> AgentSettings:
        async with self._sessions.begin() as db:
            await administration.require_super_admin(db, principal)
            row = await db.get(AgentSettingsRow, 1, with_for_update=body is not None)
            if body is not None:
                row.policy = body.model_dump(mode="json")
            return _policy(row)

    async def servers(
        self, administration: AdministrationPort, principal: Principal
    ) -> list[McpServerView]:
        async with self._sessions.begin() as db:
            await administration.require_super_admin(db, principal)
            rows = await db.scalars(
                select(McpServerRow).order_by(McpServerRow.name, McpServerRow.id)
            )
            return [_server_view(row) for row in rows]

    @staticmethod
    async def _find(db: AsyncSession, server_id: UUID, *, lock: bool = False) -> McpServerRow:
        row = await db.get(McpServerRow, server_id, with_for_update=lock)
        if row is None:
            raise McpServerUnavailable
        return row

    async def save_server(
        self,
        administration: AdministrationPort,
        principal: Principal,
        body: SaveMcpServer,
        server_id: UUID | None = None,
    ) -> McpServerView:
        async with self._sessions.begin() as db:
            await administration.require_super_admin(db, principal)
            validate_endpoint(body.endpoint, None, allow_fake_ip=False)
            row = (
                await self._find(db, server_id, lock=True)
                if server_id is not None
                else McpServerRow(id=uuid4())
            )
            _check_saved_destination(row, body, body)
            if body.bearer_token is not None:
                row.bearer_token_ciphertext = self._cipher.encrypt(body.bearer_token)
            elif body.clear_bearer_token:
                row.bearer_token_ciphertext = None
            for key, value in body.model_dump(
                exclude={"bearer_token", "clear_bearer_token"}
            ).items():
                setattr(row, key, value)
            db.add(row)
            return _server_view(row)

    async def delete_server(
        self, administration: AdministrationPort, principal: Principal, server_id: UUID
    ) -> None:
        async with self._sessions.begin() as db:
            await administration.require_super_admin(db, principal)
            await db.delete(await self._find(db, server_id, lock=True))

    async def test_server(
        self, administration: AdministrationPort, principal: Principal, body: TestMcpServer
    ) -> McpProbe:
        token = body.bearer_token
        async with self._sessions.begin() as db:
            await administration.require_super_admin(db, principal)
            if body.server_id is not None:
                row = await self._find(db, body.server_id)
                _check_saved_destination(row, body, body)
                if token is None and not body.clear_bearer_token and row.bearer_token_ciphertext:
                    token = SecretStr(self._cipher.decrypt(row.bearer_token_ciphertext))
        return await probe_mcp(body, token)

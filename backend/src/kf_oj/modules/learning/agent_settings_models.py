from uuid import UUID

from sqlalchemy import CheckConstraint, SmallInteger, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from kf_oj.infra.db.base import Base


class AgentSettingsRow(Base):
    __tablename__ = "agent_settings"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    policy: Mapped[dict] = mapped_column(JSONB)


class McpServerRow(Base):
    __tablename__ = "agent_mcp_servers"
    __table_args__ = (
        CheckConstraint("transport IN ('streamable_http', 'sse')", name="transport"),
        CheckConstraint("timeout_seconds BETWEEN 1 AND 60", name="timeout"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(96))
    transport: Mapped[str] = mapped_column(String(16))
    endpoint: Mapped[str] = mapped_column(String(512))
    enabled: Mapped[bool]
    allowed_tools: Mapped[list[str]] = mapped_column(JSONB)
    timeout_seconds: Mapped[int]
    bearer_token_ciphertext: Mapped[bytes | None]

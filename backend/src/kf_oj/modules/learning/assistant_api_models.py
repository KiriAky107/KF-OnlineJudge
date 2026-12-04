from sqlalchemy import CheckConstraint, SmallInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from kf_oj.infra.db.base import Base


class AssistantApiRow(Base):
    __tablename__ = "learning_assistant_api_settings"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    enabled: Mapped[bool | None]
    api_type: Mapped[str] = mapped_column(String(24))
    base_url: Mapped[str] = mapped_column(String(512))
    model: Mapped[str] = mapped_column(String(96))
    temperature: Mapped[float | None]
    max_tokens: Mapped[int]
    timeout_seconds: Mapped[int]
    api_key_ciphertext: Mapped[bytes | None]

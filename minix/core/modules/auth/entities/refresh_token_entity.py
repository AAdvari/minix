from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from minix.core.entity import SqlEntity


class RefreshTokenEntity(SqlEntity):
    __tablename__ = "auth_refresh_tokens"

    user_id: Mapped[int] = mapped_column(ForeignKey("auth_users.id"), index=True, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    # Every token rotated from one login shares a family; revoking removes the family.
    family: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

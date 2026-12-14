from datetime import datetime

from sqlalchemy import delete, update

from minix.core.repository import SqlRepository
from minix.core.modules.auth.entities import RefreshTokenEntity


class RefreshTokenRepository(SqlRepository[RefreshTokenEntity]):

    def get_by_hash(self, token_hash: str) -> RefreshTokenEntity | None:
        results = self.get_by(token_hash=token_hash)
        return results[0] if results else None

    def mark_used(self, token_id: int, used_at: datetime) -> bool:
        """True only for the first caller, so a token can be rotated once."""
        with self.get_session() as session:
            result = session.execute(
                update(self.entity)
                .where(self.entity.id == token_id, self.entity.used_at.is_(None))
                .values(used_at=used_at)
            )
            session.commit()
        return result.rowcount == 1

    def delete_family(self, family: str) -> None:
        with self.get_session() as session:
            session.execute(delete(self.entity).where(self.entity.family == family))
            session.commit()

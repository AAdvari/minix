import secrets
from datetime import datetime, timedelta, timezone

from minix.core.conf import settings
from minix.core.service import SqlService
from minix.core.modules.auth.entities import RefreshTokenEntity
from minix.core.modules.auth.repositories import RefreshTokenRepository
from minix.core.modules.auth.tokens import hash_refresh_token, new_refresh_token


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class RefreshTokenService(SqlService[RefreshTokenEntity]):
    def __init__(self, repository: RefreshTokenRepository):
        super().__init__(repository)

    def get_repository(self) -> RefreshTokenRepository:
        return self.repository

    def issue(self, user_id: int, family: str | None = None) -> str:
        token = new_refresh_token()
        self.save(RefreshTokenEntity(
            user_id=user_id,
            token_hash=hash_refresh_token(token),
            family=family or secrets.token_hex(16),
            expires_at=_now() + timedelta(seconds=int(settings.AUTH_REFRESH_TOKEN_TTL)),
        ))
        return token

    def rotate(self, token: str) -> tuple[int, str] | None:
        """Trade a refresh token for a new one. Returns (user_id, new token), or None if refused."""
        row = self.get_repository().get_by_hash(hash_refresh_token(token))
        if row is None or row.expires_at < _now():
            return None
        if not self.get_repository().mark_used(row.id, _now()):
            # Used before: someone else holds a copy, so end that whole login.
            self.get_repository().delete_family(row.family)
            return None
        return row.user_id, self.issue(row.user_id, row.family)

    def revoke(self, token: str) -> None:
        row = self.get_repository().get_by_hash(hash_refresh_token(token))
        if row is not None:
            self.get_repository().delete_family(row.family)

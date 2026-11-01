from datetime import datetime

from sqlalchemy.exc import IntegrityError

from minix.core.modules.oidc.config import OidcConfig
from minix.core.service import SqlService
from minix.core.modules.oidc.entities import OidcUserEntity
from minix.core.modules.oidc.repositories import OidcUserRepository


class OidcUserService(SqlService[OidcUserEntity]):
    def __init__(self, repository: OidcUserRepository):
        super().__init__(repository)
        self.repository: OidcUserRepository = repository
        if self._auto_create_table_enabled():
            self.ensure_table()

    @staticmethod
    def _auto_create_table_enabled() -> bool:
        # Services are built before helper services at module install, so the
        # discovery's config is not in the Registry yet; read the env directly.
        try:
            return OidcConfig.from_env().auto_create_table
        except RuntimeError:  # OIDC_ISSUER unset: module is not configured
            return False

    def get_repository(self) -> OidcUserRepository:
        return self.repository

    def ensure_table(self) -> None:
        """Create the ``oidc_users`` table if missing (idempotent).

        Called once at startup; raises if the database is unreachable.
        """
        with self.repository.get_session() as session:
            OidcUserEntity.__table__.create(bind=session.get_bind(), checkfirst=True)

    def get_by_sub(self, sub: str) -> OidcUserEntity | None:
        return self.repository.get_by_sub(sub)

    def upsert(
        self,
        *,
        sub: str,
        email: str | None = None,
        name: str | None = None,
        role: str = "user",
        touch_login: bool = True,
    ) -> OidcUserEntity:
        """Create or update the local profile for an OIDC subject.

        Writes only when something changed (or ``touch_login`` is set), so the
        per-request authentication path stays read-mostly.
        """
        entity = self.repository.get_by_sub(sub)
        if entity is None:
            entity = OidcUserEntity(
                sub=sub,
                email=email,
                name=name,
                role=role,
                last_login_at=datetime.utcnow() if touch_login else None,
            )
            try:
                return self.repository.save(entity)
            except IntegrityError:
                # A concurrent first request for the same sub inserted the row
                # between our read and write; fall through to the update path.
                entity = self.repository.get_by_sub(sub)
                if entity is None:
                    raise

        changed = False
        if email and entity.email != email:
            entity.email = email
            changed = True
        if name and entity.name != name:
            entity.name = name
            changed = True
        if role and entity.role != role:
            entity.role = role
            changed = True
        if touch_login:
            entity.last_login_at = datetime.utcnow()
            changed = True

        if changed:
            return self.repository.save(entity)
        return entity

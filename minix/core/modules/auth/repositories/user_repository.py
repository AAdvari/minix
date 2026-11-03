from minix.core.repository import SqlRepository
from minix.core.modules.auth.entities import BaseUser


class UserRepository(SqlRepository[BaseUser]):

    def get_by_email(self, email: str) -> BaseUser | None:
        results = self.get_by(email=email)
        return results[0] if results else None

from sqlalchemy.exc import IntegrityError

from minix.core.service import SqlService
from minix.core.modules.auth.entities import BaseUser
from minix.core.modules.auth.passwords import dummy_hash, hash_password, verify_password
from minix.core.modules.auth.repositories import UserRepository


class EmailTaken(Exception):
    pass


class UserService(SqlService[BaseUser]):
    def __init__(self, repository: UserRepository):
        super().__init__(repository)

    def get_repository(self) -> UserRepository:
        return self.repository

    def register(self, email: str, password: str, **fields) -> BaseUser:
        # The project's user class, as passed to auth_module(user=...).
        user = self.get_entity()(email=email.strip().lower(), password=hash_password(password), **fields)
        try:
            return self.save(user)
        except IntegrityError:
            raise EmailTaken(email)

    def authenticate(self, email: str, password: str) -> BaseUser | None:
        user = self.get_repository().get_by_email(email.strip().lower())
        if user is None:
            verify_password(password, dummy_hash())
            return None
        if not verify_password(password, user.password) or not user.is_active:
            return None
        return user

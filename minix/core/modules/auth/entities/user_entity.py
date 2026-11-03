from sqlalchemy import Boolean
from sqlalchemy.orm import Mapped, mapped_column

from minix.core.entity import SqlEntity


class BaseUser(SqlEntity):
    """Who a user is, without how they log in. A project must subclass it together with
    a login mixin, e.g. ``class User(BaseUser, EmailPasswordLogin)``, and pass that class
    to ``auth_module(user=...)``; minix ships no concrete user."""

    __abstract__ = True
    # Fixed, so the refresh-token foreign key always points at the project's user table.
    __tablename__ = "auth_users"

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    # Fields copied into the access token besides the user id. Each class lists only its
    # own; the lists of all classes are joined (see tokens.token_claims), never replaced.
    token_claims = ()

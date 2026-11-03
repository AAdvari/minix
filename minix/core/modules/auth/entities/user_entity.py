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

    # Each class lists only its own field names; joined_fields() joins the lists of every
    # class the user is built from, so a subclass adds to its parents and never replaces them.
    # Fields copied into the access token besides the user id:
    token_claims = ()
    # Fields POST /auth/register accepts besides email and password:
    register_fields = ()


def joined_fields(user_class: type, attribute: str) -> list[str]:
    names = []
    for cls in reversed(user_class.__mro__):
        for name in cls.__dict__.get(attribute, ()):
            if name not in names:
                names.append(name)
    return names

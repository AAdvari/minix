from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column


class EmailPasswordLogin:
    """Login with email and password: ``class User(BaseUser, EmailPasswordLogin)``."""

    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    # The PBKDF2 hash (see passwords.py), never the password itself.
    password: Mapped[str] = mapped_column(String(255), nullable=False)

    token_claims = ("email",)

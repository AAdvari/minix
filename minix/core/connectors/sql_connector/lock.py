"""Named locks: code that must not run twice at once, across threads and processes sharing one database."""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import Engine, text

from minix.core.connectors.sql_connector.transaction import _resolve_sql_connector

# MySQL lock names are at most 64 characters.
_MYSQL_NAME_LIMIT = 64


def lock_key(name: str) -> int:
    """The signed 64-bit key a PostgreSQL advisory lock takes for ``name``: stable across processes and releases."""
    return int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big", signed=True)


def mysql_lock_name(name: str) -> str:
    """The name a MySQL lock takes for ``name``: itself, or its hash when it is longer than MySQL allows."""
    return name if len(name) <= _MYSQL_NAME_LIMIT else hashlib.sha256(name.encode()).hexdigest()


def _lock_statements(dialect: str, name: str, wait: bool) -> tuple[str, dict, str, dict]:
    """The statements that take and release the lock on ``dialect``, each with its parameters."""
    if dialect == "postgresql":
        key = {"key": lock_key(name)}
        take = "SELECT pg_advisory_lock(:key)" if wait else "SELECT pg_try_advisory_lock(:key)"
        return take, key, "SELECT pg_advisory_unlock(:key)", key
    if dialect in ("mysql", "mariadb"):
        lock_name = mysql_lock_name(name)
        take_params = {"name": lock_name, "timeout": -1 if wait else 0}
        return "SELECT GET_LOCK(:name, :timeout)", take_params, "SELECT RELEASE_LOCK(:name)", {"name": lock_name}
    raise NotImplementedError(f"Named locks need PostgreSQL or MySQL, not {dialect}.")


@contextmanager
def lock_scope(engine: Engine, name: str, wait: bool = True) -> Iterator[bool]:
    """Hold the named lock for the block, and yield whether it was taken.

    With ``wait=True`` the block waits until the lock is free, so it always runs holding it. With
    ``wait=False`` it doesn't wait: it yields ``False`` when someone else holds the lock.
    """
    dialect = engine.dialect.name
    take, take_params, release, release_params = _lock_statements(dialect, name, wait)
    # A session-level lock, held by this connection for the whole block. It outlives transactions, so the
    # block's own work commits as usual, and the database drops it if the process dies with the connection.
    # Autocommit keeps the connection from sitting idle in a transaction while the block runs.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        try:
            result = connection.execute(text(take), take_params).scalar()
        except BaseException:
            # Interrupted while waiting: the lock may have been granted anyway. A pooled connection would keep
            # holding it; a closed one drops it.
            connection.invalidate()
            raise
        # pg_advisory_lock returns nothing once it holds the lock; the others return whether they took it.
        taken = True if wait and dialect == "postgresql" else bool(result)
        if wait and not taken:
            # GET_LOCK with no timeout only fails on an error, such as the wait being killed.
            raise RuntimeError(f"Could not take the lock {name!r}.")
        try:
            yield taken
        finally:
            if taken:
                try:
                    connection.execute(text(release), release_params)
                except BaseException:
                    connection.invalidate()
                    raise


@contextmanager
def sql_lock(name: str, wait: bool = True, connection: str = "default") -> Iterator[bool]:
    """Shorthand for ``Registry().get(SqlConnector).lock(name, wait)``.

    Example::

        from minix.core.connectors import sql_lock

        with sql_lock(f"chat-{chat_id}"):
            ...  # one at a time per chat

        with sql_lock(f"chat-{chat_id}", wait=False) as taken:
            if not taken:
                return  # someone else is on it
    """
    with _resolve_sql_connector(connection).lock(name, wait) as taken:
        yield taken

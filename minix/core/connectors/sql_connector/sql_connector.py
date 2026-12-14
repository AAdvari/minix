from contextlib import contextmanager
from typing import Iterator

from sqlalchemy.orm import Session, sessionmaker, scoped_session
from sqlalchemy import create_engine, text
import warnings
from minix.core.connectors.connector import Connector
from minix.core.connectors.sql_connector.lock import lock_scope
from minix.core.connectors.sql_connector.transaction import (
    TransactionalSessionProxy,
    active_session,
    in_transaction as _in_transaction,
    transaction_scope,
)

class SqlConnectorConfig:
    def __init__(
        self,
        username: str = None,
        password: str = None,
        host: str = None,
        port: int = None,
        database: str = None,
        driver: str = None,
        connect_timeout: int = 30,
        read_timeout: int = 60,
        write_timeout: int = 60,
        send_receive_timeout: int = 600,
        pool_timeout: int = 60,
        pool_recycle: int = 3600,
        pool_size: int = 5,
        max_overflow: int = 10,
        tcp_keepalive: bool = True,
        compression: bool = True,
        max_execution_time: int = 600,
        config_dict: dict = None,
        read_from_dict: bool = False
    ):
        if read_from_dict:
            self.read_from_dict(config_dict)
        else:
            self.username = username
            self.password = password
            self.host = host
            self.port = port
            self.database = database
            self.driver = driver

            self.connect_timeout = connect_timeout
            self.read_timeout = read_timeout
            self.write_timeout = write_timeout
            self.send_receive_timeout = send_receive_timeout
            self.pool_timeout = pool_timeout
            self.pool_recycle = pool_recycle
            # Connections kept open per engine, and how many more it may open at a peak (closed when returned).
            # SQLAlchemy's defaults; a project with many connections lowers them so its processes fit the server.
            self.pool_size = pool_size
            self.max_overflow = max_overflow
            self.tcp_keepalive = tcp_keepalive
            self.compression = compression
            self.max_execution_time = max_execution_time

    def read_from_dict(self, d: dict):
        self.username = d.get('username')
        self.password = d.get('password')
        self.host = d.get('host')
        self.port = d.get('port')
        self.database = d.get('database')
        self.driver = d.get('driver')

        self.connect_timeout = d.get('connect_timeout', 120)
        self.read_timeout = d.get('read_timeout', 120)
        self.write_timeout = d.get('write_timeout', 120)
        self.send_receive_timeout = d.get('send_receive_timeout', 600)
        self.pool_timeout = d.get('pool_timeout', 60)
        self.pool_recycle = d.get('pool_recycle', 3600)
        self.pool_size = d.get('pool_size', 5)
        self.max_overflow = d.get('max_overflow', 10)
        self.tcp_keepalive = d.get('tcp_keepalive', True)
        self.compression = d.get('compression', True)
        self.max_execution_time = d.get('max_execution_time', 600)

    def to_dict(self) -> dict:
        return {
            'username': self.username,
            'password': self.password,
            'host': self.host,
            'port': self.port,
            'database': self.database,
            'driver': self.driver,
            'connect_timeout': self.connect_timeout,
            'read_timeout': self.read_timeout,
            'write_timeout': self.write_timeout,
            'send_receive_timeout': self.send_receive_timeout,
            'pool_timeout': self.pool_timeout,
            'pool_recycle': self.pool_recycle,
            'pool_size': self.pool_size,
            'max_overflow': self.max_overflow,
            'tcp_keepalive': self.tcp_keepalive,
            'compression': self.compression,
            'max_execution_time': self.max_execution_time,
        }

    def __str__(self):
        return (
            f'username: {self.username}, password: ****, host: {self.host}, port: {self.port}, '
            f'database: {self.database}, driver: {self.driver}'
        )

class SqlConnector(Connector):
    def __init__(
        self,
        sql_connector_config: SqlConnectorConfig | None = None,
        *,
        connection: str = "default",
        settings=None,
    ):
        """Create a SQL connector.

        Prefer ``SqlConnector(connection=...)`` with ``settings.DATABASES``.
        Passing an explicit ``SqlConnectorConfig`` is deprecated but still
        supported for backward compatibility.

        Registry identity is still the bootstrap **salt**
        (``(SqlConnector(...), salt)`` / ``add_binding(..., connection=...)``).
        """
        self.connection_name = connection

        if sql_connector_config is None:
            from minix.core.conf.builders import sql_connector_config as build_sql_config

            cfg = build_sql_config(settings=settings, connection=connection)
        else:
            warnings.warn(
                "Passing SqlConnectorConfig to SqlConnector is deprecated; "
                "use SqlConnector(connection=...) with settings.DATABASES instead.",
                DeprecationWarning,
                stacklevel=2,
            )
            cfg = sql_connector_config
        self.username = cfg.username
        self.password = cfg.password
        self.host = cfg.host
        self.port = cfg.port
        self.database = cfg.database
        self.driver = self.normalize_driver(cfg.driver)

        connect_args = self._build_connect_args(cfg)

        self.engine = create_engine(
            self.get_connection_string(self.driver),
            echo=False,
            pool_pre_ping=True,
            pool_recycle=cfg.pool_recycle,
            pool_timeout=cfg.pool_timeout,
            pool_size=cfg.pool_size,
            max_overflow=cfg.max_overflow,
            connect_args=connect_args,
        )

        if self.driver == "clickhouse" and cfg.max_execution_time:
            with self.engine.connect() as conn:
                # applies for the current connection; pool_pre_ping may refresh conns,
                # so also set it at the start of work units when you open sessions.
                conn.execute(text(f"SET max_execution_time = {int(cfg.max_execution_time)}"))

        self.Session = scoped_session(
            sessionmaker(bind=self.engine, autocommit=False, autoflush=False)
        )

    @staticmethod
    def normalize_driver(driver: str | None) -> str:
        """Map aliases to a canonical SQLAlchemy driver name."""
        if not driver:
            raise Exception("Driver not supported")
        key = str(driver).strip().lower()
        aliases = {
            "postgresql": "postgresql",
            "postgres": "postgresql",
            "pgsql": "postgresql",
            "mysql": "mysql",
            "clickhouse": "clickhouse",
        }
        if key not in aliases:
            raise Exception(f"Driver not supported: {driver!r}")
        return aliases[key]

    def _build_connect_args(self, cfg: SqlConnectorConfig) -> dict:
        driver = self.normalize_driver(self.driver)
        if driver == "postgresql":
            return {
                "connect_timeout": cfg.connect_timeout,
            }

        if driver == "mysql":
            return {
                "connect_timeout": cfg.connect_timeout,
                "read_timeout": cfg.read_timeout,
                "write_timeout": cfg.write_timeout,
                # socket keepalive is enabled by default at OS level, but if you use
                # PyMySQL<1.1 there's no explicit switch; rely on OS sysctls.
            }

        if driver == "clickhouse":
            args = {
                "connect_timeout": cfg.connect_timeout,
                "send_receive_timeout": cfg.send_receive_timeout,
                "compression": cfg.compression,
            }
            try:
                if cfg.tcp_keepalive:
                    args["tcp_keepalive"] = True
            except Exception:
                pass
            return args

        raise Exception("Driver not supported")

    def open_session(self) -> Session:
        """Always open a new SQLAlchemy session (ignores any active transaction)."""
        if self.normalize_driver(self.driver) == "clickhouse":
            conn = self.engine.connect()
            conn.execute(text("SET send_logs_level = 'warning'"))  # optional
            return self.Session(bind=conn)
        return self.Session()

    def get_session(self) -> Session | TransactionalSessionProxy:
        """Return the active transaction session when present; otherwise a new one.

        Inside ``transaction()``, the returned proxy maps ``commit()`` → ``flush()``
        and ignores ``close()``, so repositories across modules share one unit of work.
        """
        shared = active_session(self)
        if shared is not None:
            return TransactionalSessionProxy(shared)
        return self.open_session()

    def in_transaction(self) -> bool:
        """True when this connector is inside ``transaction()`` on the current context."""
        return _in_transaction(self)

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Run all repository work on this connector in a single DB transaction.

        Nested ``transaction()`` calls on the same connector use SAVEPOINTs.
        On success the outermost block commits once; on error it rolls back.

        Prefer the short form ``sql_transaction()`` from
        ``minix.core.connectors`` when using the default registry connector.

        Example::

            with sql_transaction():
                order_repo.save(order)
                payment_repo.save(payment)
        """
        with transaction_scope(self) as session:
            yield session

    @contextmanager
    def lock(self, name: str, wait: bool = True) -> Iterator[bool]:
        """Hold a named lock for the block, shared by every process using this database (PostgreSQL or MySQL).

        Yields whether it was taken: with ``wait=False`` it isn't when someone else holds it. Not re-entrant:
        taking the same lock again inside the block waits forever. Holds one pooled connection for the block.

        Prefer the short form ``sql_lock()`` from ``minix.core.connectors`` when using the default registry
        connector.

        Example::

            with connector.lock(f"chat-{chat_id}"):
                ...  # one at a time per chat

            with connector.lock(f"chat-{chat_id}", wait=False) as taken:
                if not taken:
                    return  # someone else is on it
        """
        with lock_scope(self.engine, name, wait) as taken:
            yield taken

    def execute_raw(self, sql: str, params: dict | None = None):
        """Execute one raw SQL statement (bound params) in its own transaction."""
        with self.engine.connect() as conn:
            result = conn.execute(text(sql), params or {})
            conn.commit()
            return result

    def get_engine(self):
        return self.engine

    def get_connection_string(self, driver: str) -> str:
        normalized = self.normalize_driver(driver)
        if normalized == "postgresql":
            return self.get_postgresql_connection_string()
        if normalized == "mysql":
            return self.get_mysql_connection_string()
        if normalized == "clickhouse":
            return self.clickhouse_connection_string()
        raise Exception(f"Driver not supported: {driver!r}")

    def get_postgresql_connection_string(self) -> str:
        return (
            f"postgresql+psycopg://{self.username}:{self.password}"
            f"@{self.host}:{self.port}/{self.database}"
        )

    def get_mysql_connection_string(self) -> str:
        return f"mysql+pymysql://{self.username}:{self.password}@{self.host}:{self.port}/{self.database}"

    def clickhouse_connection_string(self) -> str:
        return f"clickhouse+native://{self.username}:{self.password}@{self.host}:{self.port}/{self.database}"

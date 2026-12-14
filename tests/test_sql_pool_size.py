"""A connection's pool size comes from its DATABASES entry.

A project with one connection per database role opens one engine per role in every process; with SQLAlchemy's
default pool (5 kept, 10 more at a peak) each engine keeps up to five idle connections, and a few processes run the
server out of connections. Setting POOL_SIZE / MAX_OVERFLOW per connection lets the project keep that in check.
No database is needed: the engine is built but never connects."""

import unittest
from types import SimpleNamespace

from minix.core.conf.builders import sql_connector_config
from minix.core.connectors import SqlConnector


def _settings(**entry):
    return SimpleNamespace(DATABASES={"default": {
        "USER": "u", "PASSWORD": "p", "HOST": "localhost", "PORT": 5432, "NAME": "db", "DRIVER": "postgresql",
        **entry,
    }})


class PoolSizeTests(unittest.TestCase):
    def test_without_settings_the_pool_is_sqlalchemys_default(self):
        pool = SqlConnector(settings=_settings()).engine.pool
        self.assertEqual((pool.size(), pool._max_overflow), (5, 10))

    def test_a_connection_sets_its_own_pool_size(self):
        pool = SqlConnector(settings=_settings(POOL_SIZE=1, MAX_OVERFLOW=4)).engine.pool
        self.assertEqual((pool.size(), pool._max_overflow), (1, 4))

    def test_lower_case_names_work_too(self):
        pool = SqlConnector(settings=_settings(pool_size=2, max_overflow=0)).engine.pool
        self.assertEqual((pool.size(), pool._max_overflow), (2, 0))

    def test_the_config_carries_the_sizes_through_a_dict(self):
        cfg = sql_connector_config(settings=_settings(POOL_SIZE=3, MAX_OVERFLOW=1))
        copy = type(cfg)(config_dict=cfg.to_dict(), read_from_dict=True)
        self.assertEqual((copy.pool_size, copy.max_overflow), (3, 1))

    def test_sizes_given_as_text_are_numbers(self):
        # Settings read from the environment arrive as strings.
        pool = SqlConnector(settings=_settings(POOL_SIZE="1", MAX_OVERFLOW="4")).engine.pool
        self.assertEqual((pool.size(), pool._max_overflow), (1, 4))


if __name__ == "__main__":
    unittest.main()

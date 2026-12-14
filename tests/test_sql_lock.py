"""Named locks. Set MINIX_TEST_POSTGRES_PORT and/or MINIX_TEST_MYSQL_PORT (user/password minix, MySQL
database minix) to also run them against a real database."""

import os
import threading
import unittest
import uuid
from contextlib import contextmanager

from sqlalchemy import create_engine

from minix.core.connectors import SqlConnector, sql_lock
from minix.core.connectors.sql_connector.lock import lock_key, lock_scope, mysql_lock_name
from minix.core.registry import Registry


class LockNameTests(unittest.TestCase):
    def test_a_name_always_gives_the_same_key(self):
        self.assertEqual(lock_key("chat-12"), lock_key("chat-12"))
        self.assertNotEqual(lock_key("chat-12"), lock_key("chat-13"))
        self.assertTrue(-(2**63) <= lock_key("chat-12") < 2**63)

    def test_the_key_does_not_change_between_releases(self):
        # Processes on different minix versions must agree on the key, or they stop excluding each other.
        self.assertEqual(lock_key("chat-12"), 3366010116490222526)

    def test_mysql_names_fit_its_64_character_limit(self):
        self.assertEqual(mysql_lock_name("chat-12"), "chat-12")
        long_name = "x" * 65
        self.assertEqual(len(mysql_lock_name(long_name)), 64)
        self.assertNotEqual(mysql_lock_name(long_name), mysql_lock_name("y" * 65))

    def test_other_databases_are_refused(self):
        with self.assertRaises(NotImplementedError):
            with lock_scope(create_engine("sqlite://"), "chat-12"):
                pass


class _FakeConnector:
    def __init__(self):
        self.calls = []

    @contextmanager
    def lock(self, name, wait=True):
        self.calls.append((name, wait))
        yield wait


class SqlLockShorthandTests(unittest.TestCase):
    def setUp(self):
        # Put the registry back as it was, so other tests see their own connectors.
        registry, keys = Registry().registry, (SqlConnector, f"{SqlConnector}_reports")
        saved = {key: registry[key] for key in keys if key in registry}

        def restore():
            for key in keys:
                registry.pop(key, None)
            registry.update(saved)

        self.addCleanup(restore)

    def test_it_takes_the_lock_on_the_registered_connector(self):
        default, reports = _FakeConnector(), _FakeConnector()
        Registry().register(SqlConnector, default)
        Registry().register(SqlConnector, reports, salt="reports")

        with sql_lock("chat-12") as taken:
            self.assertTrue(taken)
        with sql_lock("chat-13", wait=False, connection="reports") as taken:
            self.assertFalse(taken)

        self.assertEqual((default.calls, reports.calls), ([("chat-12", True)], [("chat-13", False)]))

    def test_a_missing_connector_is_reported(self):
        Registry().register(SqlConnector, None)
        with self.assertRaises(RuntimeError):
            with sql_lock("chat-12"):
                pass


class _DatabaseLockTests:
    """The same checks on each database; subclasses give the URL."""

    url: str

    def setUp(self):
        # Two engines, as two processes would have: a database lock is re-entrant within one connection, so
        # checking "is it free?" on a connection that may have held it would hide a lock that was never released.
        self.engine, self.other = create_engine(self.url), create_engine(self.url)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.other.dispose)
        # A fresh name per test, so tests never share a lock.
        self.name = f"test-{uuid.uuid4().hex}"

    def test_a_held_lock_is_not_taken_by_others_until_released(self):
        with lock_scope(self.engine, self.name) as taken:
            with lock_scope(self.other, self.name, wait=False) as taken_meanwhile:
                pass
        with lock_scope(self.other, self.name, wait=False) as taken_after:
            pass

        self.assertEqual((taken, taken_meanwhile, taken_after), (True, False, True))

    def test_different_names_do_not_block_each_other(self):
        with lock_scope(self.engine, self.name):
            with lock_scope(self.other, f"{self.name}-other", wait=False) as taken:
                self.assertTrue(taken)

    def test_a_long_name_works(self):
        long_name = self.name * 3
        with lock_scope(self.engine, long_name):
            with lock_scope(self.other, long_name, wait=False) as taken:
                self.assertFalse(taken)

    def test_waiting_runs_the_block_once_the_holder_is_done(self):
        entered, order = threading.Event(), []

        def wait_then_take():
            with lock_scope(self.other, self.name):
                entered.set()
                order.append("waiter")

        with lock_scope(self.engine, self.name):
            waiter = threading.Thread(target=wait_then_take)
            waiter.start()
            # The waiter can't take the lock while this block holds it.
            self.assertFalse(entered.wait(timeout=0.5))
            order.append("holder")
        waiter.join(timeout=5)

        self.assertEqual(order, ["holder", "waiter"])

    def test_the_lock_is_released_when_the_block_fails(self):
        with self.assertRaises(RuntimeError):
            with lock_scope(self.engine, self.name):
                raise RuntimeError("failed")

        with lock_scope(self.other, self.name, wait=False) as taken:
            self.assertTrue(taken)


@unittest.skipUnless(os.environ.get("MINIX_TEST_POSTGRES_PORT"), "set MINIX_TEST_POSTGRES_PORT")
class PostgresLockTests(_DatabaseLockTests, unittest.TestCase):
    url = f"postgresql+psycopg://minix:minix@localhost:{os.environ.get('MINIX_TEST_POSTGRES_PORT')}/postgres"


@unittest.skipUnless(os.environ.get("MINIX_TEST_MYSQL_PORT"), "set MINIX_TEST_MYSQL_PORT")
class MysqlLockTests(_DatabaseLockTests, unittest.TestCase):
    url = f"mysql+pymysql://minix:minix@localhost:{os.environ.get('MINIX_TEST_MYSQL_PORT')}/minix"

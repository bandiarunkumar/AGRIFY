"""
Unit tests for AGRIFY safe database initialization.

Covers:
  * init_db_safe() skips create_all() when tables already exist
  * init_db_safe() calls create_all() only when no tables exist
  * idempotent behavior across repeated calls (simulates concurrent workers)
  * api.py import path no longer invokes db.create_all()

No real database is required; the SQLAlchemy engine/inspector are mocked.
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


class TestInitDbSafe(unittest.TestCase):
    """Tests for backend/init_db.py :func:`init_db_safe`."""

    def test_skips_create_all_when_tables_exist(self):
        """Existing tables -> create_all() must NOT be called."""
        with patch("init_db.inspect") as mock_inspect, patch(
            "init_db.db.create_all"
        ) as mock_create_all:
            mock_inspector = MagicMock()
            mock_inspector.get_table_names.return_value = [
                "farm_profiles",
                "users",
                "weather_snapshots",
            ]
            mock_inspect.return_value = mock_inspector

            from init_db import init_db_safe

            created = init_db_safe()

            self.assertFalse(created, "init_db_safe should report no creation")
            mock_create_all.assert_not_called()

    def test_calls_create_all_when_no_tables(self):
        """Empty schema -> create_all() MUST be called exactly once."""
        with patch("init_db.inspect") as mock_inspect, patch(
            "init_db.db.create_all"
        ) as mock_create_all:
            mock_inspector = MagicMock()
            mock_inspector.get_table_names.return_value = []
            mock_inspect.return_value = mock_inspector

            from init_db import init_db_safe

            created = init_db_safe()

            self.assertTrue(created, "init_db_safe should report creation")
            mock_create_all.assert_called_once()

    def test_idempotent_across_repeated_calls(self):
        """
        Simulate two workers racing: first call finds no tables (creates),
        second call finds tables (skips). create_all() invoked exactly once.
        """
        call_state = {"created": False}

        def fake_inspect(engine):
            mock_inspector = MagicMock()
            if not call_state["created"]:
                mock_inspector.get_table_names.return_value = []
            else:
                mock_inspector.get_table_names.return_value = ["farm_profiles"]
            return mock_inspector

        with patch("init_db.inspect", side_effect=fake_inspect), patch(
            "init_db.db.create_all"
        ) as mock_create_all:

            from init_db import init_db_safe

            # First "worker" creates the schema.
            self.assertTrue(init_db_safe())
            call_state["created"] = True

            # Second "worker" sees existing tables and skips.
            self.assertFalse(init_db_safe())

            mock_create_all.assert_called_once()


class TestApiImportNoCreateAll(unittest.TestCase):
    """Ensure api.py does not execute schema DDL at import time."""

    def test_importing_api_does_not_call_create_all(self):
        """
        Mock db.create_all, then import api. The import must complete without
        invoking create_all, proving schema creation is removed from the
        import/startup path.
        """
        with patch("api.db.create_all") as mock_create_all:
            # Force a fresh import of api so module-level code runs under the mock.
            import importlib
            import api as api_module

            importlib.reload(api_module)

            mock_create_all.assert_not_called()


if __name__ == "__main__":
    unittest.main()

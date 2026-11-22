import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from core.logger import Logger


class LoggerMigrationTests(unittest.TestCase):
    def test_existing_database_without_pid_column_is_migrated(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            database_path = os.path.join(temporary_directory, "dot.db")
            connection = sqlite3.connect(database_path)
            connection.execute(
                """CREATE TABLE access_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    device TEXT NOT NULL,
                    process TEXT NOT NULL,
                    duration INTEGER DEFAULT 0
                )"""
            )
            connection.commit()
            connection.close()

            logger = Logger.__new__(Logger)
            logger.db_path = database_path
            logger.init_db()

            connection = sqlite3.connect(database_path)
            columns = {
                row[1] for row in connection.execute(
                    "PRAGMA table_info(access_log)"
                ).fetchall()
            }
            connection.close()

            self.assertIn("pid", columns)
            self.assertIn("duration", columns)


if __name__ == "__main__":
    unittest.main()

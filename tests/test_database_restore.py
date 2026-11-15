import contextlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vinyl_labels import db
from vinyl_labels.profiles import ProfileError


class DatabaseRestoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "collection.db"
        self.enterContext(patch.object(db, "DB_PATH", self.path))
        db.init_db()
        with contextlib.closing(db.get_connection()) as conn:
            conn.execute("INSERT INTO releases (release_id, artist, title) VALUES (1, 'Artist', 'Original')")
            conn.commit()
        self.snapshot = db.backup_database()

    def title(self, path=None):
        with contextlib.closing(sqlite3.connect(path or self.path)) as conn:
            return conn.execute("SELECT title FROM releases WHERE release_id = 1").fetchone()[0]

    def modify(self, snapshot, sql):
        with contextlib.closing(sqlite3.connect(snapshot)) as conn:
            conn.executescript(sql)

    def test_wal_round_trip_keeps_inode_and_saves_current_database(self):
        reader = db.get_connection()
        self.addCleanup(reader.close)
        self.modify(self.path, "UPDATE releases SET title = 'Changed'")
        inode = self.path.stat().st_ino
        safety = db.restore_database(self.snapshot)
        self.assertEqual(self.title(), "Original")
        self.assertEqual(self.title(safety), "Changed")
        self.assertEqual(self.path.stat().st_ino, inode)
        self.assertEqual(reader.execute("SELECT title FROM releases").fetchone()[0], "Original")
        self.assertEqual(reader.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_restore_can_recreate_missing_database(self):
        self.path.unlink()
        self.assertIsNone(db.restore_database(self.snapshot))
        self.assertEqual(self.title(), "Original")

    def test_wrong_profile_rejected_without_new_backup_or_data_change(self):
        self.modify(self.snapshot, "UPDATE collection_identity SET profile_id = 'alex'")
        before = db.list_backups()
        with self.assertRaises(ProfileError):
            db.restore_database(self.snapshot)
        self.assertEqual(db.list_backups(), before)
        self.assertEqual(self.title(), "Original")

    def test_wrong_account_rejected(self):
        self.modify(self.path, "UPDATE collection_identity SET discogs_username = 'one'")
        self.modify(self.snapshot, "UPDATE collection_identity SET discogs_username = 'two'")
        with self.assertRaises(ProfileError):
            db.restore_database(self.snapshot)

    def test_future_schema_rejected(self):
        self.modify(self.snapshot, f"PRAGMA user_version = {db.SCHEMA_VERSION + 1}")
        with self.assertRaisesRegex(ValueError, "newer"):
            db.restore_database(self.snapshot)
        self.assertEqual(self.title(), "Original")

    def test_corrupt_missing_and_active_files_rejected(self):
        bad = self.root / "invalid.db"
        bad.write_text("not a database")
        for path, error in ((bad, sqlite3.Error), (self.root / "missing.db", FileNotFoundError),
                            (self.path, ValueError)):
            with self.subTest(path=path), self.assertRaises(error):
                db.restore_database(path)
        self.assertEqual(self.title(), "Original")

    def test_unrelated_sqlite_database_rejected(self):
        other = self.root / "other.db"
        with contextlib.closing(sqlite3.connect(other)) as conn:
            conn.execute("CREATE TABLE unrelated (id INTEGER)")
        with self.assertRaisesRegex(ValueError, "not a supported"):
            db.restore_database(other)

    def test_legacy_requires_explicit_trust(self):
        self.modify(self.snapshot, "DROP TABLE collection_identity; PRAGMA user_version = 8;")
        with self.assertRaisesRegex(ValueError, "allow-legacy"):
            db.restore_database(self.snapshot)
        db.restore_database(self.snapshot, allow_legacy=True)
        db.init_db()
        self.assertEqual(self.title(), "Original")

    def test_external_backup_and_newest_first_listing(self):
        first = db.backup_database(self.root / "external")
        second = db.backup_database(self.root / "external")
        self.assertEqual(db.list_backups(self.root / "external"), [second, first])
        self.assertEqual(self.title(second), "Original")

    def test_broken_foreign_keys_rejected(self):
        self.modify(self.snapshot, "INSERT INTO tracks (release_id, title) VALUES (999, 'Orphan')")
        with self.assertRaisesRegex(ValueError, "broken"):
            db.restore_database(self.snapshot)

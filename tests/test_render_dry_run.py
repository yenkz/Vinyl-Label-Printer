import contextlib
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from vinyl_labels.commands import render_labels


class RenderDryRunTests(unittest.TestCase):
    def test_reports_decisions_without_modifying_database_or_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = root / "library.db"
            output = root / "labels"
            output.mkdir()
            with sqlite3.connect(database) as conn:
                conn.executescript("""
                    CREATE TABLE releases (release_id INTEGER PRIMARY KEY, artist TEXT, title TEXT);
                    CREATE TABLE tracks (id INTEGER PRIMARY KEY, release_id INTEGER, sort_order INTEGER,
                                         bpm REAL, bpm_verified INTEGER, bpm_unknown_approved INTEGER);
                    INSERT INTO releases VALUES (1, 'Artist', 'New'), (2, 'Artist', 'Updated'),
                                                (3, 'Artist', 'Same'), (4, 'Artist', 'Blocked'),
                                                (5, 'Artist', 'Empty');
                    INSERT INTO tracks VALUES (1, 1, 0, 128, 1, 0), (2, 2, 0, 128, 1, 0),
                                              (3, 3, 0, 128, 1, 0), (4, 4, 0, 128, 0, 0);
                """)
            current = Image.new("RGB", (8, 8), "white")
            Image.new("RGB", (8, 8), "black").save(output / "Artist - Updated (2).png")
            current.save(output / "Artist - Same (3).png")
            (output / "Old name (4).png").write_bytes(b"blocked artifact")
            (output / "Orphan (99).png").write_bytes(b"orphan artifact")
            before = {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}
            with (
                patch.object(render_labels, "database_path", return_value=database),
                patch.object(render_labels, "OUTPUT_DIR", output),
                patch.object(render_labels, "load_fonts", return_value=(None,) * 4),
                patch.object(render_labels, "render_release", return_value=current),
                patch.object(render_labels, "init_db") as initialize,
                patch.object(render_labels.subprocess, "run") as preview,
            ):
                report = io.StringIO()
                with contextlib.redirect_stdout(report):
                    self.assertEqual(render_labels.main(["--dry-run", "--view"]), 0)
                text = report.getvalue()
                for expected in ("Would generate:", "Would update:", "Unchanged:", "Blocked:",
                                 "Skipped:", "1 new, 1 updated, 1 unchanged, 1 blocked, 1 empty"):
                    self.assertIn(expected, text)
                initialize.assert_not_called()
                preview.assert_not_called()
                with contextlib.redirect_stdout(io.StringIO()) as forced:
                    self.assertEqual(render_labels.main(["--dry-run", "--all"]), 0)
                self.assertIn("1 new, 2 updated, 0 unchanged", forced.getvalue())
                with contextlib.redirect_stdout(io.StringIO()) as filtered:
                    self.assertEqual(render_labels.main(["--dry-run", "Same"]), 0)
                self.assertIn("0 new, 1 updated", filtered.getvalue())
                self.assertNotIn("Blocked:", filtered.getvalue())
            after = {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}
            self.assertEqual(before, after)

    def test_missing_database_is_not_created(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "missing.db"
            with patch.object(render_labels, "database_path", return_value=database):
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(render_labels.main(["--dry-run"]), 1)
            self.assertFalse(database.exists())

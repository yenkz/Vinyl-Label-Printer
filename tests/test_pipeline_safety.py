"""Regression coverage for decisions crossing slow pipeline stages."""

import contextlib
import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from vinyl_labels import audio_matching, db
from vinyl_labels.commands import (
    analyze_bpm,
    edit_bpm,
    enrich_beatport,
    enrich_spotify,
    print_labels,
    render_labels,
)
from vinyl_labels.locking import artifact_lock


class PipelineSafetyTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.enterContext(patch.object(db, "DB_PATH", self.root / "collection.db"))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        db.init_db()
        with contextlib.closing(db.get_connection()) as conn:
            conn.execute("INSERT INTO releases (release_id, artist, title) VALUES (1, 'Artist', 'Album')")
            conn.execute("INSERT INTO tracks (id,release_id,position,title,sort_order) VALUES (1,1,'A1','Song',0)")
            conn.commit()

    def track(self):
        with contextlib.closing(db.get_connection()) as conn:
            return dict(conn.execute("SELECT * FROM tracks WHERE id = 1").fetchone())

    def test_shorter_title_does_not_identify_a_different_song(self):
        self.assertFalse(audio_matching.title_matches("Make Me", "Artist - Make Me Feel"))
        self.assertTrue(audio_matching.title_matches("Make Me", "Artist - Make Me [ABC123]"))

    def test_confirmation_rejects_unseen_values(self):
        edit_bpm.save_bpm(1, 130)
        edit_bpm.save_key(1, "Dm")
        self.assertFalse(edit_bpm.confirm_bpm(1, 120))
        self.assertFalse(edit_bpm.confirm_key(1, "Am"))

    def test_no_work_beatport_preserves_explicit_key_choice(self):
        with contextlib.closing(db.get_connection()) as conn:
            db.record_key_source(conn, 1, "beatport", "Am")
            db.record_key_source(conn, 1, "essentia", "Dm")
            db.mark_workflow_step(conn, 1, "beatport")
            conn.commit()
        edit_bpm.use_key_source(1, "essentia")
        self.assertEqual(enrich_beatport.main([]), 0)
        self.assertEqual(self.track()["key"], "Dm")

    def test_manual_edits_survive_slow_analysis(self):
        def analyze(*args, **kwargs):
            edit_bpm.save_bpm(1, 142)
            edit_bpm.save_key(1, "Dm")
            return analyze_bpm.AudioAnalysis(bpm=128, key="Am"), analyze_bpm.AudioSource(platform="youtube")
        with patch.object(analyze_bpm, "analyze_track", side_effect=analyze):
            self.assertEqual(analyze_bpm.main(["--pace", "0"]), 0)
        self.assertEqual((self.track()["bpm"], self.track()["key"]), (142, "Dm"))

    def test_partial_measurement_retries_remaining_field(self):
        source = analyze_bpm.AudioSource(platform="youtube")
        with patch.object(analyze_bpm, "analyze_track", return_value=(analyze_bpm.AudioAnalysis(bpm=128), source)):
            self.assertEqual(analyze_bpm.main(["--pace", "0"]), 1)
        with patch.object(analyze_bpm, "analyze_track", return_value=(analyze_bpm.AudioAnalysis(key="Am"), source)) as analyze:
            self.assertEqual(analyze_bpm.main(["--pace", "0"]), 0)
            self.assertFalse(analyze.call_args.kwargs["need_bpm"])
            self.assertTrue(analyze.call_args.kwargs["need_key"])

    def test_full_refresh_failure_resumes_without_all(self):
        with contextlib.closing(db.get_connection()) as conn:
            db.mark_workflow_step(conn, 1, "beatport")
            db.record_bpm_source(conn, 1, "beatport", None)
            conn.commit()
        with patch.object(enrich_beatport, "current_token", return_value="token"), patch.object(enrich_beatport, "search_beatport", side_effect=enrich_beatport.BeatportError("offline")):
            self.assertEqual(enrich_beatport.main(["--all"]), 1)
        with patch.object(enrich_beatport, "current_token", return_value="token"), patch.object(enrich_beatport, "search_beatport", return_value=None) as search, patch.object(enrich_beatport.time, "sleep"):
            self.assertEqual(enrich_beatport.main([]), 0)
            search.assert_called_once()

    def test_stale_png_is_rejected(self):
        edit_bpm.save_bpm(1, 120)
        output = self.root / "labels"
        with patch.object(render_labels, "OUTPUT_DIR", output):
            render_labels.main([])
        image = next(output.glob("*.png"))
        self.assertEqual(print_labels.validated_images([image]), ([image], []))
        edit_bpm.save_bpm(1, 130)
        self.assertEqual(print_labels.validated_images([image]), ([], [image]))

    def test_render_and_print_are_serialized(self):
        entered = threading.Event()
        release = threading.Event()
        second = threading.Event()
        @artifact_lock
        def first(arguments=None):
            entered.set()
            release.wait(3)
        @artifact_lock
        def other(arguments=None):
            second.set()
        a = threading.Thread(target=first)
        b = threading.Thread(target=other)
        a.start()
        self.assertTrue(entered.wait(2))
        b.start()
        try:
            self.assertFalse(second.wait(0.1))
        finally:
            release.set()
            a.join(3)
            b.join(3)
        self.assertTrue(second.is_set())

    def test_album_match_does_not_bypass_spotify_track_artist(self):
        candidate = {"title": "Intro", "artists": ["Unrelated Person"]}
        self.assertIsNone(enrich_spotify.choose_spotify_track(
            [candidate], "Correct Person", "Intro", release_already_matched=True,
        ))

    def test_beatport_rejects_different_artist_or_remix(self):
        from tests.test_provider_failures import Response
        candidate = {"id": 1, "name": "Signal", "mix_name": "Someone Else Remix",
                     "artists": [{"name": "Other Artist"}], "length_ms": 360000}
        with patch.object(enrich_beatport, "current_token", return_value="token"), patch.object(enrich_beatport.requests, "get", return_value=Response({"results": [candidate]})):
            self.assertIsNone(enrich_beatport.search_beatport("Artist", "Signal", 360))

import contextlib
import html
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from tests.test_provider_failures import Response, connect, create_database
from vinyl_labels.commands import analyze_bpm, enrich_bandcamp


def candidate(title="Echoes", artist="Tom Carruthers", url="https://label.bandcamp.com/track/echoes"):
    return {"type": "t", "name": title, "band_name": artist, "item_url_path": url}


def track_page(title="Echoes", artist="Tom Carruthers", duration=317.004, **extra):
    data = {
        "artist": artist,
        "current": {"id": 1, "type": "track", "title": title},
        "trackinfo": [{"track_id": 1, "title": title, "duration": duration}],
        **extra,
    }
    return Response(text=f'<div data-tralbum="{html.escape(json.dumps(data))}"></div>')


def album_result(title="MW 012 / Harry Wills - Hush EP", artist="Mood Waves"):
    return {"type": "a", "name": title, "band_name": artist,
            "item_url_path": "https://label.bandcamp.com/album/release"}


def album_page(title="MW 012 / Harry Wills - Hush EP", artist="Mood Waves", tracks=None):
    return track_page(artist=artist, current={"id": 1, "type": "album", "title": title},
                      trackinfo=tracks or [])


class BandcampAlbumSearchTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(enrich_bandcamp.time, "sleep"))
        self.stack.enter_context(patch.object(enrich_bandcamp, "_request_pacer", enrich_bandcamp._RequestPacer()))

    def test_label_owned_release_is_matched_using_the_artist_in_the_actual_album_title(self):
        with (
            patch.object(enrich_bandcamp.requests, "post",
                         return_value=Response({"auto": {"results": [album_result()]}})),
            patch.object(enrich_bandcamp.requests, "get", return_value=album_page()) as page,
        ):
            found = enrich_bandcamp.search_album_bandcamp("Harry Wills", "Hush EP", "MW012")
        self.assertIsNotNone(found)
        self.assertEqual(found["trackinfo"], [])  # Physical-only releases do not invent durations.
        page.assert_called_once()

    def test_and_ampersand_ep_and_catalog_decoration_do_not_prevent_album_discovery(self):
        title = "Jhobei - Between Dreams & Delirium [BIZR006]"
        with (
            patch.object(enrich_bandcamp.requests, "post", side_effect=[
                Response({"auto": {"results": []}}),
                Response({"auto": {"results": [album_result(title, "Jhobei")]}}),
            ]) as search,
            patch.object(enrich_bandcamp.requests, "get", return_value=album_page(title, "Jhobei")),
        ):
            found = enrich_bandcamp.search_album_bandcamp("Jhobei", "Between Dreams And Delirium EP", "BIZR006")
        self.assertIsNotNone(found)
        self.assertEqual(
            [call.kwargs["json"]["search_text"] for call in search.call_args_list],
            ["Jhobei Between Dreams And Delirium EP", "Jhobei Between Dreams Delirium"],
        )

    def test_catalog_query_can_find_a_release_and_page_artist_can_differ_from_search_label(self):
        with (
            patch.object(enrich_bandcamp.requests, "post", side_effect=[
                Response({"auto": {"results": []}}),
                Response({"auto": {"results": []}}),
                Response({"auto": {"results": [album_result("Hush", "Label")]}}),
            ]) as search,
            patch.object(enrich_bandcamp.requests, "get", return_value=album_page("Hush", "Harry Wills")),
        ):
            found = enrich_bandcamp.search_album_bandcamp("Harry Wills", "Hush E.P.", "MW012")
        self.assertIsNotNone(found)
        self.assertEqual(search.call_args.kwargs["json"]["search_text"], "Harry Wills MW012")

    def test_search_artist_credit_cannot_override_a_different_artist_or_title_on_the_page(self):
        for page in (album_page("Hush EP", "Someone Else"), album_page("Other EP", "Harry Wills")):
            with (
                self.subTest(page=page.text),
                patch.object(enrich_bandcamp.requests, "post",
                             return_value=Response({"auto": {"results": [album_result("Hush EP", "Harry Wills")]}})),
                patch.object(enrich_bandcamp.requests, "get", return_value=page) as fetch,
            ):
                self.assertIsNone(enrich_bandcamp.search_album_bandcamp("Harry Wills", "Hush EP", "MW012"))
                fetch.assert_called_once()  # Duplicate search results do not repeat page downloads.

    def test_aliases_are_queried_independently(self):
        self.assertEqual(
            enrich_bandcamp._album_queries("First Artist / Alias", "Album", "CAT01"),
            ["First Artist Album", "Alias Album", "First Artist CAT01", "Alias CAT01"],
        )

    def test_broader_queries_do_not_admit_another_album_sharing_one_title_word(self):
        with (
            patch.object(enrich_bandcamp.requests, "post",
                         return_value=Response({"auto": {"results": [album_result("Lost In A Groove", "Tom Carruthers")]}})),
            patch.object(enrich_bandcamp.requests, "get") as page,
        ):
            self.assertIsNone(enrich_bandcamp.search_album_bandcamp("Tom Carruthers", "Lost World EP", "CAT01"))
        page.assert_not_called()


class BandcampTrackSearchTests(unittest.TestCase):
    def setUp(self):
        sleeper = patch.object(enrich_bandcamp.time, "sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)
        pacer = patch.object(enrich_bandcamp, "_request_pacer", enrich_bandcamp._RequestPacer())
        pacer.start()
        self.addCleanup(pacer.stop)

    def test_both_commands_reject_lost_in_a_groove_without_fetching_audio(self):
        response = Response({"auto": {"results": [candidate("Lost In A Groove")]}})
        with (
            patch.object(enrich_bandcamp.requests, "post", return_value=response),
            patch.object(enrich_bandcamp.requests, "get") as page,
            patch.object(analyze_bpm, "YoutubeDL") as downloader,
        ):
            self.assertIsNone(
                enrich_bandcamp.search_track_bandcamp("Tom Carruthers", "Lost World", "EYA022")
            )
            self.assertEqual(
                analyze_bpm.search_bandcamp("Tom Carruthers", "Lost World", None, "EYA022"),
                ([], []),
            )
        page.assert_not_called()
        downloader.assert_not_called()

    def test_search_uses_each_artist_and_catalog_and_deduplicates_matches(self):
        found = candidate("Snapshot", "Jhobei")
        with patch.object(
            enrich_bandcamp.requests, "post",
            return_value=Response({"auto": {"results": [found]}}),
        ) as search:
            self.assertEqual(
                enrich_bandcamp.search_track_candidates("B.Love / Jhobei", "Snapshot", "CAT01"),
                [found],
            )
        self.assertEqual(
            [call.kwargs["json"]["search_text"] for call in search.call_args_list],
            ["B.Love Snapshot", "Jhobei Snapshot", "CAT01 Snapshot"],
        )

    def test_search_rejects_another_artist_sharing_one_name(self):
        with patch.object(
            enrich_bandcamp.requests, "post",
            return_value=Response({"auto": {"results": [candidate(artist="Tom Someone")]}}),
        ):
            self.assertEqual(enrich_bandcamp.search_track_candidates("Tom Carruthers", "Echoes"), [])

    def test_malformed_search_and_request_failures_are_retryable(self):
        for payload in ({"auto": {"results": [None]}}, {"auto": {"results": {"bad": 1}}}):
            with (
                self.subTest(payload=payload),
                patch.object(enrich_bandcamp.requests, "post", return_value=Response(payload)),
                self.assertRaises(enrich_bandcamp.BandcampError),
            ):
                enrich_bandcamp.search_track_candidates("Artist", "Track")
        with (
            patch.object(enrich_bandcamp.requests, "post", side_effect=requests.Timeout("timeout")),
            self.assertRaises(enrich_bandcamp.BandcampError),
        ):
            enrich_bandcamp.search_track_candidates("Artist", "Track")

    def test_audio_metadata_is_rechecked_after_search(self):
        with (
            patch.object(analyze_bpm, "search_track_candidates", return_value=[candidate("Lost World")]),
            patch.object(analyze_bpm, "YoutubeDL") as downloader,
        ):
            downloader.return_value.__enter__.return_value.extract_info.return_value = {
                "title": "Tom Carruthers - Lost In A Groove", "duration": 300,
            }
            self.assertEqual(analyze_bpm.search_bandcamp("Tom Carruthers", "Lost World", None), ([], []))


class BandcampTrackPageTests(unittest.TestCase):
    def duration_from(self, pages):
        found = [candidate(url=f"https://artist.bandcamp.com/track/echoes-{i}")
                 for i in range(len(pages))]
        with (
            patch.object(enrich_bandcamp, "search_track_candidates", return_value=found),
            patch.object(enrich_bandcamp.requests, "get", side_effect=pages),
            patch.object(enrich_bandcamp.time, "sleep"),
        ):
            return enrich_bandcamp.search_track_bandcamp("Tom Carruthers", "Echoes")

    def test_current_track_id_selects_the_track_not_another_album_entry(self):
        page = track_page(trackinfo=[
            {"track_id": 2, "title": "Echoes", "duration": 30},
            {"track_id": 1, "title": "Echoes", "duration": 317.004},
        ])
        self.assertEqual(self.duration_from([page]), 317.004)

    def test_page_artist_and_title_must_still_match(self):
        for page in (track_page(artist="Tom Someone"), track_page(title="Echo")):
            with self.subTest(page=page.text):
                self.assertIsNone(self.duration_from([page]))

    def test_different_durations_are_ambiguous_but_duplicate_uploads_are_allowed(self):
        self.assertIsNone(self.duration_from([track_page(duration=300), track_page(duration=400)]))
        self.assertEqual(self.duration_from([track_page(), track_page()]), 317.004)

    def test_missing_or_invalid_metadata_is_retryable(self):
        for page in (
            Response(text="<html>temporarily unavailable</html>"),
            track_page(duration=None),
            track_page(duration="unknown"),
            track_page(current={}),
            track_page(trackinfo=[]),
        ):
            with self.subTest(page=page.text), self.assertRaises(enrich_bandcamp.BandcampError):
                self.duration_from([page])


class BandcampRequestPacingTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.delays = []
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.pacer = enrich_bandcamp._RequestPacer()
        self.stack.enter_context(patch.object(enrich_bandcamp, "_request_pacer", self.pacer))
        self.stack.enter_context(patch.object(enrich_bandcamp.time, "monotonic", side_effect=lambda: self.now))
        self.stack.enter_context(patch.object(enrich_bandcamp.time, "sleep", side_effect=self.sleep))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def sleep(self, seconds):
        self.delays.append(seconds)
        self.now += seconds

    def limited(self, retry_after=None):
        response = Response(status=429)
        response.headers = {} if retry_after is None else {"Retry-After": retry_after}
        return response

    def test_search_and_page_requests_share_one_pacer(self):
        starts = []

        def search(*_args, **_kwargs):
            starts.append(self.now)
            return Response({"auto": {"results": []}})

        def page(*_args, **_kwargs):
            starts.append(self.now)
            return track_page()

        with (
            patch.object(enrich_bandcamp.requests, "post", side_effect=search),
            patch.object(enrich_bandcamp.requests, "get", side_effect=page),
        ):
            enrich_bandcamp.search_album_bandcamp("Artist", "Release")
            enrich_bandcamp.search_album_bandcamp("Other Artist", "Other Release")
            enrich_bandcamp.read_album_page("https://artist.bandcamp.com/album/release")
        self.assertEqual(starts, [0, 2, 4])

    def test_retry_after_seconds_are_honored_and_a_success_can_continue(self):
        with patch.object(
            enrich_bandcamp.requests, "post",
            side_effect=[self.limited("7"), Response({"auto": {"results": []}})],
        ) as search:
            self.assertIsNone(enrich_bandcamp.search_album_bandcamp("Artist", "Release"))
        self.assertEqual(search.call_count, 2)
        self.assertEqual(self.delays, [7])
        self.assertEqual(self.pacer.interval, 4)

    def test_retry_after_http_date_is_honored(self):
        with patch.object(enrich_bandcamp.time, "time", return_value=0):
            self.assertEqual(
                enrich_bandcamp._retry_after_seconds(self.limited("Thu, 01 Jan 1970 00:00:09 GMT"), 0),
                9,
            )

    def test_absent_or_invalid_retry_after_uses_exponential_backoff(self):
        for value in (None, "invalid", "-10", "nan", "inf"):
            with self.subTest(value=value):
                self.assertEqual(enrich_bandcamp._retry_after_seconds(self.limited(value), 1), 30)
        with patch.object(
            enrich_bandcamp.requests, "post",
            side_effect=[self.limited(), self.limited(), Response({"auto": {"results": []}})],
        ):
            self.assertIsNone(enrich_bandcamp.search_album_bandcamp("Artist", "Release"))
        self.assertEqual(self.delays, [15, 30])

    def test_persistent_429_stops_queries_and_further_requests_in_this_process(self):
        with patch.object(enrich_bandcamp.requests, "post", return_value=self.limited()) as search:
            with self.assertRaises(enrich_bandcamp.BandcampRateLimitError):
                enrich_bandcamp.search_track_candidates("Artist", "Track", "CAT01")
            with self.assertRaises(enrich_bandcamp.BandcampRateLimitError):
                enrich_bandcamp.search_album_bandcamp("Artist", "Release")
        self.assertEqual(search.call_count, 3)
        self.assertEqual(self.delays, [15, 30])

    def test_long_retry_after_stops_instead_of_retrying_too_soon(self):
        request = Mock(return_value=self.limited("120"))
        with self.assertRaises(enrich_bandcamp.BandcampRateLimitError) as caught:
            enrich_bandcamp._bandcamp_request(request, "https://bandcamp.com")
        self.assertEqual(caught.exception.retry_after, 120)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(self.delays, [])

    def test_page_rate_limit_does_not_try_another_track_page(self):
        with (
            patch.object(enrich_bandcamp, "search_track_candidates", return_value=[candidate(), candidate(url="other")]),
            patch.object(enrich_bandcamp.requests, "get", return_value=self.limited("120")) as page,
            self.assertRaises(enrich_bandcamp.BandcampRateLimitError),
        ):
            enrich_bandcamp.search_track_bandcamp("Tom Carruthers", "Echoes")
        page.assert_called_once()


class BandcampWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "collection.db"
        create_database(self.path)
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        for item in (
            patch.object(enrich_bandcamp, "init_db"),
            patch.object(enrich_bandcamp, "get_connection", side_effect=lambda: connect(self.path)),
            patch.object(enrich_bandcamp.time, "sleep"),
            patch.object(enrich_bandcamp, "_request_pacer", enrich_bandcamp._RequestPacer()),
        ):
            self.stack.enter_context(item)

    def run_command(self, arguments=None):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = enrich_bandcamp.main(arguments or [])
        return status, output.getvalue()

    def test_album_miss_fills_only_matching_missing_tracks_and_never_downloads_cover(self):
        with connect(self.path) as conn:
            conn.execute("UPDATE releases SET artist = 'Tom Carruthers', catno = 'EYA022'")
            conn.execute("UPDATE tracks SET title = 'Echoes'")
            conn.execute("INSERT INTO tracks (id, release_id, title) VALUES (11, 1, 'Lost World')")
            conn.execute("INSERT INTO tracks (id, release_id, title, duration_display) "
                         "VALUES (12, 1, 'Existing', '4:00')")

        def search(_url, *, json, **_kwargs):
            if json["search_filter"] == "a":
                results = []
            elif "Echoes" in json["search_text"]:
                results = [candidate()]
            else:
                results = [candidate("Lost In A Groove")]
            return Response({"auto": {"results": results}})

        with (
            patch.object(enrich_bandcamp.requests, "post", side_effect=search),
            patch.object(enrich_bandcamp.requests, "get", return_value=track_page()),
            patch.object(enrich_bandcamp, "download_cover") as cover,
        ):
            status, output = self.run_command()
        with connect(self.path) as conn:
            self.assertEqual(
                [tuple(row) for row in conn.execute("SELECT title, duration_display FROM tracks ORDER BY id")],
                [("Echoes", "5:17"), ("Lost World", None), ("Existing", "4:00")],
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM workflow_steps").fetchone()[0], 1)
        self.assertEqual(status, 0)
        self.assertIn("no matching album found", output)
        self.assertIn("1 durations from individual tracks", output)
        self.assertNotIn("not on Bandcamp", output)
        cover.assert_not_called()

    def test_incomplete_album_uses_fallback_only_for_remaining_tracks_and_credited_artist(self):
        with connect(self.path) as conn:
            conn.execute("INSERT INTO tracks (id, release_id, title, artist) VALUES (11, 1, 'Other', 'Guest')")
        with (
            patch.object(enrich_bandcamp, "search_album_bandcamp", return_value={"item_url_path": "album"}),
            patch.object(enrich_bandcamp, "read_album_page", return_value=([{"title": "Track", "duration": 240}], None)),
            patch.object(enrich_bandcamp, "search_track_bandcamp", return_value=300) as track_search,
        ):
            status, _output = self.run_command()
        self.assertEqual(status, 0)
        track_search.assert_called_once_with("Guest", "Other", None)

    def test_verified_album_metadata_is_reused_and_fills_the_missing_duration(self):
        album = {**album_result("Release", "Artist"),
                 "trackinfo": [{"title": "Track", "duration": 240}], "cover_url": None}
        with (
            patch.object(enrich_bandcamp, "search_album_bandcamp", return_value=album),
            patch.object(enrich_bandcamp, "read_album_page") as page,
            patch.object(enrich_bandcamp, "search_track_bandcamp") as tracks,
        ):
            status, output = self.run_command()
        with connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT duration_display FROM tracks WHERE id=10").fetchone()[0], "4:00")
        self.assertEqual(status, 0)
        self.assertIn("1 durations", output)
        page.assert_not_called()
        tracks.assert_not_called()

    def test_physical_only_album_explains_why_durations_stay_missing(self):
        album = {**album_result("Release", "Artist"), "trackinfo": [], "cover_url": None}
        with (
            patch.object(enrich_bandcamp, "search_album_bandcamp", return_value=album),
            patch.object(enrich_bandcamp, "search_track_bandcamp", return_value=None),
        ):
            status, output = self.run_command()
        self.assertEqual(status, 0)
        self.assertIn("album found; no track durations published", output)
        self.assertNotIn("no matching album found", output)

    def test_partial_updates_survive_a_failure_and_the_release_remains_pending(self):
        with connect(self.path) as conn:
            conn.execute("INSERT INTO tracks (id, release_id, sort_order, title) VALUES (11, 1, 2, 'Other')")
        with (
            patch.object(enrich_bandcamp, "search_album_bandcamp", return_value=None),
            patch.object(enrich_bandcamp, "search_track_bandcamp", side_effect=[240, enrich_bandcamp.BandcampError("offline")]),
        ):
            status, output = self.run_command()
        with connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT duration_display FROM tracks WHERE id=10").fetchone()[0], "4:00")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM workflow_steps").fetchone()[0], 0)
        self.assertEqual(status, 1)
        self.assertIn("will retry", output)

    def test_rate_limit_saves_partial_updates_and_stops_before_later_tracks(self):
        with connect(self.path) as conn:
            conn.executemany(
                "INSERT INTO tracks (id, release_id, sort_order, title) VALUES (?, 1, ?, ?)",
                [(11, 2, "Other"), (12, 3, "Later")],
            )
        with (
            patch.object(enrich_bandcamp, "search_album_bandcamp", return_value=None),
            patch.object(enrich_bandcamp, "search_track_bandcamp",
                         side_effect=[240, enrich_bandcamp.BandcampRateLimitError(60)]) as search,
        ):
            status, output = self.run_command()
        with connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT duration_display FROM tracks WHERE id=10").fetchone()[0], "4:00")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM workflow_steps").fetchone()[0], 0)
        self.assertEqual(search.call_count, 2)
        self.assertEqual(status, 1)
        self.assertIn("stopping with progress saved", output)
        self.assertIn("Resume with: python -m vinyl_labels bandcamp", output)
        self.assertNotIn("Next step:", output)

    def test_interrupted_full_refresh_resumes_only_unfinished_releases_by_default(self):
        with connect(self.path) as conn:
            conn.executemany(
                "INSERT INTO releases (release_id, artist, title) VALUES (?, ?, 'Album')",
                [(2, "Second"), (3, "Third")],
            )
            conn.executemany("INSERT INTO workflow_steps (release_id, step) VALUES (?, 'bandcamp')",
                             [(1,), (2,), (3,)])
        with (
            patch.object(enrich_bandcamp, "search_album_bandcamp",
                         side_effect=[None, enrich_bandcamp.BandcampRateLimitError(60)]) as albums,
            patch.object(enrich_bandcamp, "search_track_bandcamp", return_value=240),
        ):
            status, output = self.run_command(["--all"])
        self.assertEqual(status, 1)
        self.assertEqual(albums.call_count, 2)
        with connect(self.path) as conn:
            self.assertEqual(
                [row[0] for row in conn.execute("SELECT release_id FROM workflow_steps WHERE step='bandcamp'")],
                [1],
            )
        with patch.object(enrich_bandcamp, "search_album_bandcamp", return_value=None) as albums:
            status, output = self.run_command()
        self.assertEqual(status, 0)
        self.assertIn("Records to check on Bandcamp: 2", output)
        self.assertEqual(albums.call_count, 2)


if __name__ == "__main__":
    unittest.main()

import contextlib
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vinyl_labels import cli, db, paths, profiles
from vinyl_labels.commands import bpm_manual, edit_bpm, fetch_discogs
from vinyl_labels.commands import profiles as profile_command

from .test_fetch_refresh import release, track


class ProfileFixtures:
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.addCleanup(self.directory.cleanup)
        self.enterContext(patch.object(profiles, "PROJECT_ROOT", self.root))
        self.enterContext(patch.object(paths, "PROJECT_ROOT", self.root))
        self.enterContext(patch.object(profile_command, "PROJECT_ROOT", self.root))
        self.enterContext(patch.object(db, "DB_PATH", self.root / "vinyl_labels.db"))
        self.enterContext(patch.dict(os.environ, {
            profiles.PROFILE_ENV: "mine", "DISCOGS_USERNAME": "", "FRIEND_TOKEN": "test-secret",
        }))
        self.mine = profiles.load_profile("mine")
        self.alex = self.add_profile("alex", "Alex", "alexuser")
        self.sam = self.add_profile("sam", "Sam", "samuser")

    def add_profile(self, profile_id, name, username):
        root = self.root / "collections" / profile_id
        root.mkdir(parents=True)
        (root / "profile.json").write_text(json.dumps({
            "name": name, "username": username,
            "credential": "environment", "token_env": "FRIEND_TOKEN",
        }))
        return profiles.load_profile(profile_id)

    def seed(self, profile, bpm=128):
        with profiles.use_profile(profile):
            db.init_db()
            db.bind_collection(profile.username or "myuser")
            with db.get_connection() as conn:
                conn.execute("INSERT INTO releases (release_id, artist, title) VALUES (1, 'Artist', 'Album')")
                conn.execute(
                    "INSERT INTO tracks (id, release_id, position, title, sort_order, bpm)"
                    " VALUES (1, 1, 'A1', 'Song', 0, ?)", (bpm,),
                )
                db.record_bpm_source(conn, 1, "manual", bpm)

    def bpm(self, profile):
        with profiles.use_profile(profile), contextlib.closing(db.get_connection()) as conn:
            return conn.execute("SELECT bpm FROM tracks WHERE id = 1").fetchone()[0]


class CollectionProfileTests(ProfileFixtures, unittest.TestCase):
    def test_default_profile_preserves_existing_locations(self):
        self.assertEqual(self.mine.db_path, self.root / "vinyl_labels.db")
        self.assertEqual(self.mine.relative_path("covers"), "covers")
        self.assertEqual(self.alex.db_path, self.root / "collections/alex/collection.db")
        self.assertEqual(self.alex.relative_path("labels_output"), "collections/alex/labels_output")

    def test_unknown_or_unsafe_profile_never_falls_back_to_mine(self):
        for profile_id in ("missing", "../mine", "Mine", "", "/tmp", "alex/../mine"):
            with self.subTest(profile_id=profile_id), self.assertRaises(profiles.ProfileError):
                profiles.load_profile(profile_id)
        self.assertFalse(self.mine.db_path.exists())

    def test_same_track_and_release_ids_have_independent_analysis_and_backups(self):
        self.seed(self.mine, 128)
        self.seed(self.alex, 132)
        with profiles.use_profile(self.alex):
            backup = db.backup_database()
            edit_bpm.save_bpm(1, 140)
        self.assertEqual(self.bpm(self.mine), 128)
        self.assertEqual(self.bpm(self.alex), 140)
        self.assertEqual(backup.parent, self.alex.root / "backups")
        self.assertFalse((self.mine.root / "backups").exists())

    def test_copying_a_database_to_another_profile_is_rejected(self):
        self.seed(self.mine)
        with profiles.use_profile(self.mine):
            backup = db.backup_database()
        shutil.copyfile(backup, self.alex.db_path)
        with profiles.use_profile(self.alex), self.assertRaises(profiles.ProfileError):
            db.init_db()
        self.assertEqual(self.bpm(self.mine), 128)

    def test_account_binding_rejects_changed_username_and_account_id(self):
        self.seed(self.alex)
        with profiles.use_profile(self.alex):
            db.bind_collection("alexuser", 123)
            for username, user_id in (("someoneelse", 123), ("alexuser", 456)):
                with self.subTest(username=username), self.assertRaises(profiles.ProfileError):
                    db.bind_collection(username, user_id)
        self.assertEqual(self.bpm(self.alex), 128)

    def test_friend_token_never_falls_back_to_default_token(self):
        with patch.dict(os.environ, {"FRIEND_TOKEN": "", "DISCOGS_USER_TOKEN": "mine-secret"}):
            with self.assertRaises(profiles.ProfileError):
                profiles.read_token(self.alex)

    def test_keychain_credentials_are_scoped_to_the_project_and_never_printed(self):
        profile = profiles.Profile("alex", "Alex", "alexuser", credential="keychain")
        output = io.StringIO()
        with (
            patch.object(profiles.sys, "platform", "darwin"),
            patch.object(profiles.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout="private-token\n",
            )) as run,
            contextlib.redirect_stdout(output),
        ):
            profiles.store_token(profile.id, "private-token")
            self.assertEqual(profiles.read_token(profile), "private-token")
        for call in run.call_args_list:
            arguments = call.args[0]
            self.assertEqual(arguments[arguments.index("-a") + 1], f"{self.root.resolve()}:alex")
        self.assertNotIn("private-token", output.getvalue())

    def test_next_step_hints_preserve_friend_profile(self):
        with profiles.use_profile(self.alex):
            self.assertEqual(profiles.command_hint("print --test"), "python -m vinyl_labels --profile alex print --test")
            self.assertEqual(profiles.make_hint("edit"), "make edit profile=alex")

    def test_wrong_friend_account_is_rejected_before_database_creation(self):
        client = SimpleNamespace(identity=lambda: SimpleNamespace(username="myuser"))
        with (
            profiles.use_profile(self.alex),
            patch.object(fetch_discogs.discogs_client, "Client", return_value=client),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(fetch_discogs.main([]), 2)
        self.assertFalse(self.alex.db_path.exists())
        self.assertFalse(self.mine.db_path.exists())

    def test_default_collection_rejects_another_account_after_binding(self):
        self.seed(self.mine)
        client = SimpleNamespace(identity=lambda: SimpleNamespace(username="someoneelse"))
        with (
            profiles.use_profile(self.mine),
            patch.object(fetch_discogs.config, "DISCOGS_USER_TOKEN", "token"),
            patch.object(fetch_discogs.discogs_client, "Client", return_value=client),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(fetch_discogs.main([]), 2)
        self.assertEqual(self.bpm(self.mine), 128)

    def test_friend_sync_removals_leave_my_database_untouched(self):
        for profile in (self.mine, self.alex):
            self.seed(profile)
            with profiles.use_profile(profile), db.get_connection() as conn:
                conn.execute("INSERT INTO releases (release_id, title) VALUES (2, 'Keep mine')")
        folder = SimpleNamespace(count=1, releases=[SimpleNamespace(
            id=1, release=release(1, "Album", [track("A1", "Song")]),
        )])
        client = SimpleNamespace(identity=lambda: SimpleNamespace(
            username="alexuser", id=123, collection_folders=[folder],
        ))
        with (
            profiles.use_profile(self.alex),
            patch.object(fetch_discogs.discogs_client, "Client", return_value=client),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(fetch_discogs.main([]), 0)
        for profile, count in ((self.mine, 2), (self.alex, 1)):
            with profiles.use_profile(profile), contextlib.closing(db.get_connection()) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM releases").fetchone()[0], count)

    def test_cli_pins_every_workflow_subprocess_without_changing_parent_environment(self):
        with patch.object(cli.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main([
                    "--profile", "alex", "workflow", "--steps", "fetch,beatport,bandcamp,spotify,render",
                ]), 0)
        self.assertEqual(run.call_count, 5)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["env"][profiles.PROFILE_ENV], "alex")
        self.assertEqual(os.environ[profiles.PROFILE_ENV], "mine")

    def test_csv_with_any_other_owner_is_rejected_before_updates(self):
        self.seed(self.alex)
        path = self.alex.root / "bpm_pending.csv"
        path.write_text("profile_id,track_id,bpm\nalex,1,140\nmine,1,150\n")
        with (
            profiles.use_profile(self.alex), patch.object(bpm_manual, "CSV_PATH", path),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(bpm_manual.import_csv(), 2)
        self.assertEqual(self.bpm(self.alex), 128)

    def test_friend_csv_requires_profile_but_legacy_default_csv_still_works(self):
        self.seed(self.alex)
        path = self.alex.root / "bpm_pending.csv"
        path.write_text("track_id,bpm\n1,140\n")
        with (
            profiles.use_profile(self.alex), patch.object(bpm_manual, "CSV_PATH", path),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(bpm_manual.import_csv(), 2)
        self.assertEqual(self.bpm(self.alex), 128)

    def test_profile_creation_verifies_owner_and_stores_only_credential_reference(self):
        with patch.object(profile_command, "verify_token") as verify:
            with contextlib.redirect_stdout(io.StringIO()):
                status = profile_command.main([
                    "add", "lee", "--name", "Lee", "--username", "leeuser",
                    "--token-env", "FRIEND_TOKEN",
                ])
        self.assertEqual(status, 0)
        verify.assert_called_once_with("test-secret", "leeuser")
        saved = (self.root / "collections/lee/profile.json").read_text()
        self.assertIn("FRIEND_TOKEN", saved)
        self.assertNotIn("test-secret", saved)
        self.assertEqual((self.root / "collections/lee/profile.json").stat().st_mode & 0o777, 0o600)

    def test_failed_credential_verification_creates_no_profile(self):
        with patch.object(profile_command, "verify_token", side_effect=profiles.ProfileError("Wrong owner")):
            with contextlib.redirect_stdout(io.StringIO()):
                status = profile_command.main([
                    "add", "lee", "--name", "Lee", "--username", "leeuser",
                    "--token-env", "FRIEND_TOKEN",
                ])
        self.assertEqual(status, 2)
        self.assertFalse((self.root / "collections/lee").exists())

    def test_real_command_processes_isolate_covers_csv_labels_and_print_history(self):
        script = '''
import io, json, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from PIL import Image
import vinyl_labels.paths as paths
paths.PROJECT_ROOT = Path(sys.argv[1])
from vinyl_labels import profiles
profiles.PROJECT_ROOT = paths.PROJECT_ROOT
from vinyl_labels import common, db
from vinyl_labels.commands import bpm_manual, render_labels, print_labels
db.init_db()
profile = profiles.current_profile()
db.bind_collection(profile.username or "myuser")
with db.get_connection() as conn:
    conn.execute("INSERT INTO releases (release_id, artist, title) VALUES (42, 'Artist', 'Album')")
    conn.execute("INSERT INTO tracks (id, release_id, position, title, sort_order) VALUES (1, 42, 'A1', 'Song', 0)")
bpm_manual.export_csv()
image = io.BytesIO()
Image.new('RGB', (20, 20), 'white').save(image, format='PNG')
with patch.object(common.requests, 'get', return_value=SimpleNamespace(status_code=200, content=image.getvalue())):
    cover = common.download_cover('https://example.invalid/cover', 42)
with db.get_connection() as conn:
    conn.execute("UPDATE releases SET cover_path = ?", (cover,))
    conn.execute("UPDATE tracks SET bpm = ?, bpm_verified = 1", (float(sys.argv[2]),))
render_labels.main([])
print_labels.main(['--test'])
label = next(render_labels.OUTPUT_DIR.glob('*.png'))
if profile.id != 'mine':
    print_labels.move_to_printed(label)
print(json.dumps({'db': str(db.DB_PATH), 'cover': cover, 'csv': str(bpm_manual.CSV_PATH)}))
'''
        for profile, bpm in ((self.mine, 128), (self.alex, 132)):
            result = subprocess.run(
                [sys.executable, "-c", script, str(self.root), str(bpm)],
                env={**os.environ, profiles.PROFILE_ENV: profile.id},
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            output = json.loads(result.stdout.splitlines()[-1])
            self.assertEqual(Path(output["db"]), profile.db_path)
            self.assertEqual(Path(output["csv"]).parent, profile.root)
            self.assertTrue((self.root / output["cover"]).exists())
        self.assertTrue(list((self.mine.root / "labels_output").glob("*.png")))
        self.assertFalse(list((self.alex.root / "labels_output").glob("*.png")))
        self.assertTrue(list((self.alex.root / "labels_output/printed").glob("*.png")))
        self.assertEqual(self.bpm(self.mine), 128)
        self.assertEqual(self.bpm(self.alex), 132)


class CollectionEditorTests(ProfileFixtures, unittest.TestCase):
    def start_server(self):
        self.seed(self.mine, 128)
        self.seed(self.alex, 132)
        server = ThreadingHTTPServer(("127.0.0.1", 0), edit_bpm.Handler)
        server.collection_routes = True
        server.launch_profile = self.alex
        server.editor_session = "test-session"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def http(self, server, method, path, profile_id=None, payload=None, session="test-session"):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        headers = {"X-Collection-Id": profile_id or "", "X-Editor-Session": session}
        connection.request(method, path, body=json.dumps(payload) if payload else None, headers=headers)
        response = connection.getresponse()
        status, body, location = response.status, response.read(), response.getheader("Location")
        connection.close()
        return status, body, location

    def test_switching_urls_keeps_saves_bound_to_their_original_collection(self):
        server = self.start_server()
        status, _, location = self.http(server, "GET", "/")
        self.assertEqual((status, location), (302, "/collections/alex/"))
        for profile in (self.mine, self.alex):
            status, body, _ = self.http(server, "GET", f"/collections/{profile.id}/")
            self.assertEqual(status, 200)
            self.assertIn(f'"id": "{profile.id}"'.encode(), body)
        # A delayed save from the old mine tab still targets mine after viewing Alex.
        status, _, _ = self.http(server, "POST", "/collections/mine/api/bpm", "mine", {"id": 1, "bpm": 140})
        self.assertEqual(status, 200)
        self.assertEqual(self.bpm(self.mine), 140)
        self.assertEqual(self.bpm(self.alex), 132)
        status, body, _ = self.http(server, "GET", "/collections/alex/api/data", "alex")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["releases"][0]["tracks"][0]["bpm"], 132)

    def test_wrong_collection_header_or_stale_session_never_writes(self):
        server = self.start_server()
        for profile_id, session in (("mine", "test-session"), ("alex", "previous-session")):
            status, _, _ = self.http(
                server, "POST", "/collections/alex/api/bpm", profile_id, {"id": 1, "bpm": 150}, session,
            )
            self.assertEqual(status, 409)
        self.assertEqual(self.bpm(self.mine), 128)
        self.assertEqual(self.bpm(self.alex), 132)

    def test_concurrent_collection_requests_have_independent_database_contexts(self):
        server = self.start_server()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(
                self.http, server, "POST", f"/collections/{profile.id}/api/bpm",
                profile.id, {"id": 1, "bpm": bpm},
            ) for profile, bpm in ((self.mine, 140), (self.alex, 150))]
            self.assertEqual([future.result()[0] for future in futures], [200, 200])
        self.assertEqual(self.bpm(self.mine), 140)
        self.assertEqual(self.bpm(self.alex), 150)

    def test_cover_urls_never_cross_collections(self):
        server = self.start_server()
        for profile in (self.mine, self.alex):
            (profile.root / "covers").mkdir()
            (profile.root / "covers/1.jpg").write_bytes(profile.id.encode())
            status, body, _ = self.http(server, "GET", f"/collections/{profile.id}/covers/1.jpg")
            self.assertEqual((status, body), (200, profile.id.encode()))


if __name__ == "__main__":
    unittest.main()

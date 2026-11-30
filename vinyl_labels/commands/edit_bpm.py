"""
edit_bpm.py — STEP 6: BPM and tonality editor and validator

Launches a local page (only visible on your computer) with your entire
collection, to load or correct BPMs and keys by hand without exporting and
importing CSVs: find the record, click on the BPM (or key), type the value
and done — it's saved directly to the database.

This is also where you validate the values that still need review. Each track
shows all BPM sources (Beatport, YouTube measurement, or historical sources)
side by side. Discogs + Beatport matches are already confirmed automatically;
for the remaining values, use the ✓ button or click a source pill.

The key is shown in Camelot notation ("8A"), but you can write it any way:
"8A", "Am", "f# minor" — it's saved normalized. Automatic Essentia/librosa
key candidates appear below the field; detector disagreements are highlighted
and can be resolved by choosing a candidate or confirming the current one.

How to run it:
    python -m vinyl_labels edit

It opens automatically in the browser (http://localhost:8765). To close it,
go back to the terminal and press Ctrl+C.

BPMs and keys you enter here become source 'manual' and always win: neither
fetch_discogs nor automatic searchers overwrite them.
"""

import argparse
import hashlib
import json
import re
import secrets
import threading
import webbrowser
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from vinyl_labels import config
from vinyl_labels.common import normalize_key, to_camelot
from vinyl_labels.db import get_connection, init_db, record_bpm_source, record_key_source
from vinyl_labels.paths import TEMPLATES_DIR, project_path
from vinyl_labels.profiles import (
    ProfileError,
    current_profile,
    list_profiles,
    load_profile,
    request_profile,
    use_profile,
)

COVERS_DIR = project_path(config.COVERS_DIR)

PORT = 8765

TEMPLATE_PATH = TEMPLATES_DIR / "editor.html"
PAGE = TEMPLATE_PATH.read_text(encoding="utf-8")

PENDING_BPM = """bpm IS NOT NULL
    AND (COALESCE(bpm_verified, 0) = 0 OR COALESCE(bpm_needs_review, 0) = 1)"""
PENDING_KEY = """key IS NOT NULL
    AND (COALESCE(key_verified, 0) = 0 OR COALESCE(key_needs_review, 0) = 1)"""


def pending_suggestions(conn):
    rows = conn.execute(
        f"SELECT id, ({PENDING_BPM}) AS pending_bpm, ({PENDING_KEY}) AS pending_key,"
        " bpm, bpm_source, bpm_alt, bpm_needs_review,"
        " key, key_source, key_alt, key_needs_review"
        f" FROM tracks WHERE ({PENDING_BPM}) OR ({PENDING_KEY}) ORDER BY id"
    ).fetchall()
    return {
        "version": hashlib.sha256(json.dumps([tuple(row) for row in rows]).encode()).hexdigest(),
        "bpm": sum(row["pending_bpm"] for row in rows),
        "key": sum(row["pending_key"] for row in rows),
    }


def accept_suggestions(expected):
    """Confirm the current candidates together if they still match the editor."""
    with closing(get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        suggestions = pending_suggestions(conn)
        if expected != suggestions["version"]:
            return None
        conn.execute(
            "UPDATE tracks SET bpm_alt = NULL, bpm_needs_review = 0, bpm_verified = 1"
            f" WHERE {PENDING_BPM}"
        )
        conn.execute(
            "UPDATE tracks SET key_alt = NULL, key_needs_review = 0,"
            f" key_verified = 1, key_human_approved = 1 WHERE {PENDING_KEY}"
        )
        return {"bpm": suggestions["bpm"], "key": suggestions["key"]}


def read_data():
    conn = get_connection()
    conn.execute("BEGIN")
    cursor = conn.cursor()

    # Every source that reported a BPM, per track (rows with bpm NULL are
    # "consulted and didn't have it": those are not shown).
    cursor.execute("SELECT track_id, source, bpm, detail FROM bpm_sources WHERE bpm IS NOT NULL")
    sources_by_track = {}
    for f in cursor.fetchall():
        sources_by_track.setdefault(f["track_id"], []).append(
            {"source": f["source"], "bpm": f["bpm"], "detail": f["detail"]}
        )

    cursor.execute(
        "SELECT track_id, source, key, strength, detail"
        " FROM key_sources WHERE key IS NOT NULL"
    )
    key_sources_by_track = {}
    for f in cursor.fetchall():
        key_sources_by_track.setdefault(f["track_id"], []).append(
            {
                "source": f["source"],
                "key": f["key"],
                "camelot": to_camelot(f["key"]),
                "strength": f["strength"],
                "detail": f["detail"],
            }
        )

    cursor.execute("SELECT * FROM releases ORDER BY artist, title")
    releases = []
    for release in cursor.fetchall():
        cursor.execute(
            "SELECT id, position, title, artist, duration_display, bpm, bpm_source,"
            "       bpm_alt, bpm_needs_review, bpm_verified, bpm_unknown_approved, key, key_source,"
            "       key_alt, key_needs_review, key_verified, key_strength"
            " FROM tracks WHERE release_id = ? ORDER BY sort_order, id",
            (release["release_id"],),
        )
        tracks = [
            {
                "id": t["id"],
                "position": t["position"],
                "title": t["title"],
                "artist": t["artist"],
                "duration": t["duration_display"],
                "bpm": t["bpm"],
                "source": t["bpm_source"],
                "sources": sources_by_track.get(t["id"], []),
                "alt": t["bpm_alt"],
                "review": t["bpm_needs_review"] or 0,
                "verified": t["bpm_verified"] or 0,
                "unknown_approved": t["bpm_unknown_approved"] if t["bpm"] is None else 0,
                "key": t["key"],
                "camelot": to_camelot(t["key"]),
                "key_source": t["key_source"],
                "key_sources": key_sources_by_track.get(t["id"], []),
                "key_alt": t["key_alt"],
                "key_alt_camelot": to_camelot(t["key_alt"]),
                "key_review": t["key_needs_review"] or 0,
                "key_verified": t["key_verified"] or 0,
                "key_strength": t["key_strength"],
            }
            for t in cursor.fetchall()
        ]
        if tracks:
            # The cover is downloaded by enrich_spotify.py; we only announce
            # it if the file actually exists, to avoid showing broken images.
            has_cover = bool(release["cover_path"]) and (
                project_path(release["cover_path"])
            ).exists()
            releases.append(
                {
                    "id": release["release_id"],
                    "artist": release["artist"],
                    "title": release["title"],
                    "year": release["year"],
                    "cover": has_cover,
                    "tracks": tracks,
                }
            )
    collection = current_profile().public_info()
    identity = conn.execute(
        "SELECT discogs_username FROM collection_identity WHERE singleton = 1"
    ).fetchone()
    if identity and identity["discogs_username"]:
        collection["username"] = identity["discogs_username"]
    suggestions = pending_suggestions(conn)
    conn.close()
    return {"releases": releases, "collection": collection, "suggestions": suggestions}


def save_bpm(track_id, bpm):
    # A BPM you typed yourself counts as validated (typing it IS the manual
    # validation); if you clear it, it obviously stops being validated.
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE tracks SET bpm = ?, bpm_source = ?,"
        " bpm_alt = NULL, bpm_needs_review = 0, bpm_verified = ?,"
        " bpm_unknown_approved = 0 WHERE id = ?",
        (bpm, "manual" if bpm is not None else None, int(bpm is not None), track_id),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        conn.close()
        return False
    if bpm is not None:
        record_bpm_source(conn, track_id, "manual", bpm)
    else:
        conn.execute(
            "DELETE FROM bpm_sources WHERE track_id = ? AND source = 'manual'",
            (track_id,),
        )
    conn.commit()
    conn.close()
    return True


def use_source(track_id, source):
    """The user chose a source's value (click on the pill): that BPM becomes
    the track's and is validated — choosing it by hand IS the confirmation.
    Returns the BPM, or None if the source didn't have one."""
    conn = get_connection()
    row = conn.execute(
        "SELECT bpm FROM bpm_sources WHERE track_id = ? AND source = ? AND bpm IS NOT NULL",
        (track_id, source),
    ).fetchone()
    if row is None:
        conn.close()
        return None
    cursor = conn.execute(
        "UPDATE tracks SET bpm = ?, bpm_source = ?, bpm_alt = NULL,"
        " bpm_needs_review = 0, bpm_verified = 1, bpm_unknown_approved = 0 WHERE id = ?",
        (row["bpm"], source, track_id),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        conn.close()
        return None
    conn.commit()
    conn.close()
    return row["bpm"]


def save_key(track_id, key):
    """A key you typed yourself overrides whatever was there; if you clear it,
    it's left empty (and the next enrich_beatport.py can fill it in)."""
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE tracks SET key = ?, key_source = ?, key_alt = NULL,"
        " key_needs_review = 0, key_verified = ?, key_human_approved = 1, key_strength = NULL WHERE id = ?",
        (key, "manual" if key is not None else None, int(key is not None), track_id),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        conn.close()
        return False
    if key is not None:
        record_key_source(conn, track_id, "manual", key)
    else:
        conn.execute(
            "DELETE FROM key_sources WHERE track_id = ? AND source = 'manual'",
            (track_id,),
        )
    conn.commit()
    conn.close()
    return True


def use_key_source(track_id, source):
    """Chooses one detected key and marks the user's choice as verified."""
    conn = get_connection()
    row = conn.execute(
        "SELECT key, strength FROM key_sources"
        " WHERE track_id = ? AND source = ? AND key IS NOT NULL",
        (track_id, source),
    ).fetchone()
    if row is None:
        conn.close()
        return None
    cursor = conn.execute(
        "UPDATE tracks SET key = ?, key_source = ?, key_alt = NULL,"
        " key_needs_review = 0, key_verified = 1, key_human_approved = 1, key_strength = ? WHERE id = ?",
        (row["key"], source, row["strength"], track_id),
    )
    if cursor.rowcount != 1:
        conn.rollback()
        conn.close()
        return None
    conn.commit()
    conn.close()
    return row["key"]


def confirm_key(track_id, expected=None):
    """Confirms the currently selected automatic key."""
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE tracks SET key_alt = NULL, key_needs_review = 0,"
        " key_verified = 1, key_human_approved = 1 WHERE id = ? AND key IS NOT NULL AND (? IS NULL OR key = ?)",
        (track_id, expected, expected),
    )
    confirmed = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return confirmed


def approve_unknown_bpm(track_id, approved):
    """Allow an explicitly reviewed empty BPM without inventing a value."""
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE tracks SET bpm_unknown_approved = ?, bpm_verified = 0,"
        " bpm_needs_review = 0, bpm_alt = NULL WHERE id = ? AND bpm IS NULL",
        (int(approved), track_id),
    )
    updated = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return updated


def confirm_bpm(track_id, expected=None):
    """The user reviewed the track and the saved BPM is fine: it becomes
    validated (the source stays as it was)."""
    conn = get_connection()
    cursor = conn.execute(
        "UPDATE tracks SET bpm_alt = NULL, bpm_needs_review = 0,"
        " bpm_verified = 1 WHERE id = ? AND bpm IS NOT NULL AND (? IS NULL OR bpm = ?)",
        (track_id, expected, expected),
    )
    confirmed = cursor.rowcount == 1
    conn.commit()
    conn.close()
    return confirmed


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # no noise in the terminal

    def respond(self, body, content_type="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def do_GET(self):
        self.dispatch_collection(self.get_collection)

    def do_POST(self):
        self.dispatch_collection(self.post_collection)

    def dispatch_collection(self, action):
        """Bind every request to its URL, never a mutable server-wide selection."""
        if not getattr(getattr(self, "server", None), "collection_routes", False):
            # Also permits direct handler tests of the existing editor functions.
            return action()
        path = urlsplit(self.path).path
        if self.command == "GET" and path == "/":
            self.send_response(302)
            self.send_header("Location", f"/collections/{self.server.launch_profile.id}/")
            self.end_headers()
            return
        match = re.fullmatch(r"/collections/([a-z][a-z0-9_-]{0,47})(/.*)", path)
        if not match:
            self.send_error(404)
            return
        try:
            profile = load_profile(match[1])
            self.path = match[2]
            if self.path.startswith("/api/") and (
                self.headers.get("X-Collection-Id") != profile.id
                or self.headers.get("X-Editor-Session") != self.server.editor_session
            ):
                self.send_error(409, "Editor session or collection changed. Reload this page.")
                return
            with use_profile(profile):
                if self.path.startswith("/api/"):
                    init_db()
                action()
        except ProfileError as error:
            self.send_error(409, str(error))

    def get_collection(self):
        if self.path == "/":
            context = {
                **current_profile().public_info(),
                "profiles": [profile.public_info() for profile in list_profiles()],
                "session": getattr(getattr(self, "server", None), "editor_session", ""),
                "workflow_review": self.workflow_review(),
            }
            # Prevent names containing HTML from terminating the script element.
            encoded = json.dumps(context).replace("<", "\\u003c")
            self.respond(PAGE.replace("/* COLLECTION_CONTEXT */ null", encoded), "text/html")
        elif self.path == "/api/data":
            self.respond(json.dumps(read_data()))
        elif re.fullmatch(r"/covers/\d+\.jpg", self.path):
            # Serves the covers downloaded by enrich_spotify.py. The pattern
            # only accepts "/covers/<number>.jpg", so there's no risk of
            # someone requesting other files on the machine.
            directory = current_profile().root / "covers" if request_profile() else COVERS_DIR
            file = directory / Path(self.path).name
            if file.exists():
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                self.wfile.write(file.read_bytes())
            else:
                self.send_error(404)
        else:
            self.send_error(404)

    def workflow_review(self):
        server = getattr(self, "server", None)
        return bool(getattr(server, "workflow_review", False) and current_profile() == server.launch_profile)

    def post_collection(self):
        if self.path not in (
            "/api/bpm",
            "/api/confirm",
            "/api/bpm-unknown",
            "/api/key",
            "/api/source",
            "/api/key-source",
            "/api/key-confirm",
            "/api/accept-suggestions",
            "/api/finish-review",
        ):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length < 0 or length > 16_384:
                raise ValueError
            request = json.loads(self.rfile.read(length))
            if not isinstance(request, dict):
                raise ValueError
        except ValueError:
            self.send_error(400)
            return

        if self.path == "/api/accept-suggestions":
            expected = request.get("expected")
            if not isinstance(expected, str):
                self.send_error(400)
                return
            accepted = accept_suggestions(expected)
            if accepted is None:
                self.send_error(409)
                return
            self.respond(json.dumps(accepted))
            return

        if self.path == "/api/finish-review":
            if not self.workflow_review():
                self.send_error(404)
                return
            self.respond(json.dumps({"ok": True}))
            self.server.shutdown()
            return

        try:
            track_id = int(request["id"])
        except (TypeError, ValueError, KeyError, OverflowError):
            self.send_error(400)
            return

        if self.path == "/api/bpm-unknown":
            approved = request.get("approved")
            if not isinstance(approved, bool):
                self.send_error(400)
                return
            if not approve_unknown_bpm(track_id, approved):
                self.send_error(409)
                return
            self.respond(json.dumps({"ok": True}))
            return

        if self.path == "/api/source":
            # Adopt a source's BPM (and validate it, because you chose it
            # looking at all the options).
            source = str(request.get("source") or "")
            bpm = use_source(track_id, source)
            if bpm is None:
                self.send_error(400)  # that source has no BPM for this track
                return
            self.respond(json.dumps({"ok": True, "bpm": bpm}))
            return

        if self.path == "/api/key-source":
            source = str(request.get("source") or "")
            key = use_key_source(track_id, source)
            if key is None:
                self.send_error(400)
                return
            self.respond(
                json.dumps({"ok": True, "key": key, "camelot": to_camelot(key)})
            )
            return

        if self.path == "/api/key-confirm":
            if "expected" not in request or request["expected"] is None or not confirm_key(track_id, request["expected"]):
                self.send_error(404)
                return
            self.respond(json.dumps({"ok": True}))
            return

        if self.path == "/api/key":
            # Accepts "8A", "Am", "f# minor"...; empty = clear it.
            text = str(request.get("key") or "").strip()
            key = normalize_key(text) if text else None
            if text and key is None:
                self.send_error(400)  # the key wasn't understood
                return
            if not save_key(track_id, key):
                self.send_error(404)
                return
            self.respond(json.dumps({"ok": True, "key": key, "camelot": to_camelot(key)}))
            return

        if self.path == "/api/confirm":
            if "expected" not in request or request["expected"] is None or not confirm_bpm(track_id, request["expected"]):
                self.send_error(404)
                return
        else:
            try:
                bpm = request.get("bpm")
                if bpm is not None:
                    bpm = float(bpm)
                    if not 30 <= bpm <= 300:
                        raise ValueError(bpm)
            except (TypeError, ValueError):
                self.send_error(400)
                return
            if not save_bpm(track_id, bpm):
                self.send_error(404)
                return
        self.respond(json.dumps({"ok": True}))


def main(arguments=None):
    parser = argparse.ArgumentParser(
        prog="python -m vinyl_labels edit",
        description="Open the local BPM and key editor.",
    )
    parser.add_argument("--port", type=int, default=PORT, help="local editor port (0 chooses a free port)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser automatically")
    parser.add_argument("--finish-review", action="store_true", help="enable Finish review for a workflow")
    args = parser.parse_args(arguments)
    init_db()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        print(
            f"Port {args.port} is already in use: the editor is probably already\n"
            f"open in another terminal (or was left running from before).\n"
            f"Go to http://localhost:{args.port} — and if you just updated the\n"
            f"project, close that one with Ctrl+C and run this again."
        )
        return 1
    server.collection_routes = True
    server.launch_profile = current_profile()
    server.editor_session = secrets.token_urlsafe(24)
    server.workflow_review = args.finish_review
    url = f"http://localhost:{server.server_port}/collections/{server.launch_profile.id}/"
    print(f"BPM & key editor open at {url}")
    print("(if it didn't open on its own, go to that address in your browser)")
    if args.finish_review:
        print("Click Finish review in the browser to continue the workflow. Ctrl+C cancels.\n")
    else:
        print("To stop: Ctrl+C\n")
    if not args.no_browser:
        threading.Timer(0.6, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDone. All changes were already saved.")
        if args.finish_review:
            return 130
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

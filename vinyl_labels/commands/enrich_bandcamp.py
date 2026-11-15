"""
enrich_bandcamp.py — STEP 3

Bandcamp as a backup for anything still missing, designed for underground music
and small label releases (which are usually all on Bandcamp):

  - The record cover, if step 1 didn't get it from Discogs.
  - Track durations that Discogs had empty (very common for vinyl editions,
    where no one uploaded them).

Uses the public API of bandcamp.com's search engine (the same the site's search
uses, no key needed) to find the album and extract durations and cover. Missing
durations are also searched individually when the album is absent or incomplete.
Bandcamp doesn't publish BPM or tonality: that's what the other steps are for.

How to run it:
    python -m vinyl_labels bandcamp          # newly imported records only
    python -m vinyl_labels bandcamp --all    # retry the whole collection

Normal runs skip records already attempted, including old misses. Use --all
when you want to try incomplete records again. Requests are paced individually;
rate limits get bounded backoff retries. If a full refresh stops, the default
command resumes unfinished records without repeating completed attempts.
"""

import argparse
import html
import json
import math
import re
import time
from email.utils import parsedate_to_datetime

import requests

from vinyl_labels.audio_matching import (
    artist_matches,
    build_queries,
    split_artists,
    title_matches,
)
from vinyl_labels.common import ascii_fold, download_cover, format_duration
from vinyl_labels.db import get_connection, init_db, mark_workflow_step
from vinyl_labels.paths import PROJECT_ROOT
from vinyl_labels.profiles import command_hint

# Public API (no key) used by bandcamp.com's search engine.
BANDCAMP_SEARCH_API = "https://bandcamp.com/api/bcsearch_public_api/1/autocomplete_elastic"

BROWSER = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}
REQUEST_INTERVAL_SECONDS = 2.0
RATE_LIMIT_RETRIES = 2
RATE_LIMIT_BACKOFF_SECONDS = 15.0
MAX_RETRY_WAIT_SECONDS = 60.0


class BandcampError(RuntimeError):
    """Bandcamp could not answer reliably; the operation should be retried."""


class BandcampRateLimitError(BandcampError):
    """Stop this run when bounded retries cannot clear Bandcamp's rate limit."""

    def __init__(self, retry_after):
        self.retry_after = retry_after
        super().__init__(f"Bandcamp is rate limiting requests; retry in {retry_after:g}s")


class _RequestPacer:
    def __init__(self):
        self.interval = REQUEST_INTERVAL_SECONDS
        self.next_request_at = 0.0
        self.rate_limit_error = None

    def wait(self):
        if self.rate_limit_error is not None:
            raise self.rate_limit_error
        delay = self.next_request_at - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        self.next_request_at = time.monotonic() + self.interval

    def backoff(self, seconds):
        self.interval = min(self.interval * 2, 10.0)
        self.next_request_at = max(self.next_request_at, time.monotonic() + seconds)


_request_pacer = _RequestPacer()


def _retry_after_seconds(response, attempt):
    fallback = RATE_LIMIT_BACKOFF_SECONDS * 2 ** attempt
    value = getattr(response, "headers", {}).get("Retry-After")
    if value is None:
        return fallback
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time.time()
        except (TypeError, ValueError, OverflowError):
            return fallback
    if not math.isfinite(seconds) or seconds < 0:
        return fallback
    return max(REQUEST_INTERVAL_SECONDS, seconds)


def _bandcamp_request(request, url, **kwargs):
    """Pace every request, honor 429 cooldowns, and stop after bounded retries."""
    for attempt in range(RATE_LIMIT_RETRIES + 1):
        _request_pacer.wait()
        response = request(url, **kwargs)
        if response.status_code != 429:
            response.raise_for_status()
            return response
        delay = _retry_after_seconds(response, attempt)
        if attempt == RATE_LIMIT_RETRIES or delay > MAX_RETRY_WAIT_SECONDS:
            error = BandcampRateLimitError(delay)
            _request_pacer.rate_limit_error = error
            raise error
        print(f"Bandcamp rate limit: waiting {delay:g}s before retry "
              f"{attempt + 1}/{RATE_LIMIT_RETRIES}...", flush=True)
        _request_pacer.backoff(delay)


def parse_arguments(arguments=None):
    parser = argparse.ArgumentParser(
        prog="python -m vinyl_labels bandcamp",
        description="Fill missing covers and durations from Bandcamp."
    )
    parser.add_argument(
        "--all", action="store_true", help="retry the whole collection"
    )
    return parser.parse_args(arguments)


def _search_bandcamp(query, search_filter):
    try:
        resp = _bandcamp_request(
            requests.post,
            BANDCAMP_SEARCH_API,
            json={
                "search_text": query,
                "search_filter": search_filter,
                "full_page": False,
                "fan_id": None,
            },
            timeout=15,
        )
        results = resp.json().get("auto", {}).get("results") or []
        if not isinstance(results, list):
            raise TypeError("results is not a list")
        if any(not isinstance(result, dict) for result in results):
            raise TypeError("result is not an object")
        for result in results:
            if any(result.get(key) is not None and not isinstance(result[key], str)
                   for key in ("item_url_path", "name", "band_name")):
                raise TypeError("invalid result fields")
    except requests.RequestException as error:
        raise BandcampError(f"Bandcamp search request failed: {error}") from error
    except (ValueError, TypeError, AttributeError) as error:
        raise BandcampError("Bandcamp returned an invalid search response") from error
    return results


def _album_identity_title(title):
    """Normalize album descriptors and &/and without dropping title identity."""
    title = ascii_fold(title).replace("&", " and ")
    title = re.sub(r"\b([el])\s*\.\s*p\.?", r"\1p", title, flags=re.IGNORECASE)
    return re.sub(r"\b(?:ep|lp)\b", " ", title, flags=re.IGNORECASE)


def _album_queries(artist, title, catno):
    is_various = artist.lower().startswith("various")
    artists = [] if is_various else split_artists(artist)
    cleaned = re.sub(r"\band\b", " ", _album_identity_title(title), flags=re.IGNORECASE)
    queries = []
    for album_title in (title, cleaned):
        queries.extend(f"{part} {album_title}" for part in artists)
        if not artists:
            queries.append(album_title)
    if catno:
        queries.extend(f"{part} {catno}" for part in artists)
        if not artists:
            queries.append(catno)
    unique = {}
    for query in queries:
        query = " ".join(query.split())
        if query:
            unique.setdefault(query.casefold(), query)
    return list(unique.values())


def search_album_bandcamp(artist, title, catno=None):
    """Verify a release page, including albums credited to a label in search.

    Cached page metadata lets the caller enrich it without fetching it again.
    Query simplification never relaxes the identity checks on the result.
    """
    is_various = artist.lower().startswith("various")
    wanted = _album_identity_title(title)
    seen = set()
    failures = []
    for query in _album_queries(artist, title, catno):
        try:
            results = _search_bandcamp(query, "a")
        except BandcampRateLimitError:
            raise
        except BandcampError as error:
            failures.append(str(error))
            continue
        for result in results:
            url = result.get("item_url_path")
            if result.get("type") != "a" or not url or url in seen:
                continue
            if not title_matches(wanted, _album_identity_title(result.get("name", ""))):
                continue
            seen.add(url)
            try:
                data, cover_url = _read_page_data(url)
                current = data.get("current")
                if not isinstance(current, dict) or current.get("type") != "album":
                    raise BandcampError("Bandcamp album page has no current album metadata")
                page_title = current.get("title") or ""
                if not isinstance(page_title, str):
                    raise BandcampError("Bandcamp returned an invalid album title")
                if not title_matches(wanted, _album_identity_title(page_title)):
                    continue
                # A label may own the account. Accept the artist credit from
                # the actual page's artist field or its complete album title.
                if not is_various and not artist_matches(artist, data.get("artist"), page_title):
                    continue
            except BandcampRateLimitError:
                raise
            except BandcampError as error:
                failures.append(str(error))
                continue
            return {**result, "trackinfo": data.get("trackinfo") or [], "cover_url": cover_url}
    if failures:
        raise BandcampError(" | ".join(dict.fromkeys(failures)))
    return None


def search_track_candidates(artist, title, catno=None):
    """Find complete title/artist matches for enrichment and audio analysis."""
    candidates = []
    seen = set()
    failures = []
    for query in build_queries(artist, title, catno):
        try:
            results = _search_bandcamp(query, "track")
        except BandcampRateLimitError:
            raise  # Do not issue another artist/catalog query during a cooldown.
        except BandcampError as error:
            failures.append(str(error))
            continue
        for result in results:
            url = result.get("item_url_path")
            if result.get("type") != "t" or not url or url in seen:
                continue
            if not title_matches(title, result.get("name")):
                continue
            if split_artists(artist) and not artist_matches(artist, result.get("band_name")):
                continue
            seen.add(url)
            candidates.append(result)
    if failures and not candidates:
        raise BandcampError(" | ".join(failures))
    return candidates


def _read_page_data(url):
    """Read Bandcamp player metadata without requiring the audio extra."""
    try:
        response = _bandcamp_request(requests.get, url, headers=BROWSER, timeout=20)
        page = response.text
    except requests.RequestException as error:
        raise BandcampError(f"Bandcamp page request failed: {error}") from error

    embedded = re.search(r'data-tralbum="([^"]+)"', page)
    if not embedded:
        raise BandcampError("Bandcamp page has no player metadata")
    try:
        data = json.loads(html.unescape(embedded.group(1)))
        tracks = data.get("trackinfo") or []
        if not isinstance(tracks, list) or any(not isinstance(track, dict) for track in tracks):
            raise TypeError("invalid trackinfo")
        for track in tracks:
            duration = track.get("duration")
            if duration is not None and (
                isinstance(duration, bool) or not isinstance(duration, (int, float))
                or not math.isfinite(duration) or duration <= 0
            ):
                raise ValueError("invalid duration")
    except (ValueError, TypeError, AttributeError) as error:
        raise BandcampError("Bandcamp returned invalid player metadata") from error

    cover = re.search(r'<meta property="og:image" content="([^"]+)"', page)
    return data, cover.group(1) if cover else None


def read_album_page(url):
    """Return (tracks with durations, cover URL) from a matched album page."""
    data, cover = _read_page_data(url)
    return data.get("trackinfo") or [], cover


def search_track_bandcamp(artist, title, catno=None):
    """Return a duration only for an unambiguous track match; never a cover."""
    if not split_artists(artist):
        return None  # A compilation's individual artist must be known.
    candidates = search_track_candidates(artist, title, catno)
    durations = {}
    failures = []
    for candidate in candidates:
        try:
            data, _cover = _read_page_data(candidate["item_url_path"])
            current = data.get("current")
            if not isinstance(current, dict) or current.get("id") is None:
                raise BandcampError("Bandcamp track page has no current track")
            if not artist_matches(artist, data.get("artist")):
                continue
            tracks = data.get("trackinfo") or []
            if not tracks:
                raise BandcampError("Bandcamp track page has no track metadata")
            for track in tracks:
                if track.get("track_id") != current.get("id"):
                    continue
                if not title_matches(title, track.get("title")):
                    continue
                duration = track.get("duration")
                if not duration:
                    raise BandcampError("Bandcamp track metadata has no duration")
                durations[format_duration(duration)] = duration
        except BandcampRateLimitError:
            raise
        except BandcampError as error:
            failures.append(str(error))
    if len(durations) == 1:
        return next(iter(durations.values()))
    if failures:
        raise BandcampError(" | ".join(failures))
    return None


def main(arguments=None):
    args = parse_arguments(arguments)
    process_all = args.all

    init_db()
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        "SELECT * FROM releases WHERE ? OR NOT EXISTS ("
        " SELECT 1 FROM workflow_steps"
        " WHERE workflow_steps.release_id = releases.release_id"
        "   AND step = 'bandcamp')"
        " ORDER BY artist, title",
        (int(process_all),),
    )
    releases = cursor.fetchall()
    print(f"Records to check on Bandcamp: {len(releases)}\n")
    if not releases:
        conn.close()
        print("Nothing new to check. Use --all to revisit the whole collection.")
        return 0

    if process_all:
        # Queue this refresh durably. If it stops, the default command resumes
        # every unfinished release, including those attempted in an older run.
        conn.executemany(
            "DELETE FROM workflow_steps WHERE release_id = ? AND step = 'bandcamp'",
            ((release["release_id"],) for release in releases),
        )
        conn.commit()

    stats = {"covers": 0, "durations": 0, "no_bandcamp": 0}
    provider_failed = False
    rate_limited = False
    for i, release in enumerate(releases, start=1):
        rid = release["release_id"]
        cursor.execute(
            "SELECT * FROM tracks WHERE release_id = ? ORDER BY sort_order, id",
            (rid,),
        )
        tracks_db = cursor.fetchall()

        missing_cover = not release["cover_path"] or not (PROJECT_ROOT / release["cover_path"]).exists()
        missing_durations = any(not t["duration_display"] for t in tracks_db)
        if not missing_cover and not missing_durations:
            mark_workflow_step(conn, rid, "bandcamp")
            conn.commit()
            continue  # already complete, don't waste requests

        label = f"[{i}/{len(releases)}] {release['artist']} - {release['title']}"
        artist = release["artist"]
        updates = []
        release_failed = False
        filled_durations = set()

        try:
            album = search_album_bandcamp(artist, release["title"], release["catno"])
        except BandcampRateLimitError as error:
            provider_failed = rate_limited = True
            print(f"{label}: {error}; stopping with progress saved")
            break
        except BandcampError as error:
            provider_failed = True
            print(f"{label}: {error} (will retry)")
            continue

        if album:
            try:
                if "trackinfo" in album:
                    trackinfo, cover_url = album["trackinfo"], album["cover_url"]
                else:
                    trackinfo, cover_url = read_album_page(album["item_url_path"])
            except BandcampRateLimitError as error:
                provider_failed = rate_limited = True
                print(f"{label}: {error}; stopping with progress saved")
                break
            except BandcampError as error:
                provider_failed = True
                print(f"{label}: {error} (will retry)")
                continue

            if missing_durations and not trackinfo:
                updates.append("album found; no track durations published")

            if missing_durations and trackinfo:
                durations = 0
                for t in tracks_db:
                    if t["duration_display"]:
                        continue
                    match = next(
                        (b for b in trackinfo
                         if b.get("duration") and title_matches(t["title"], b.get("title"))),
                        None,
                    )
                    if match:
                        cursor.execute(
                            "UPDATE tracks SET duration_display = ? WHERE id = ?",
                            (format_duration(match["duration"]), t["id"]),
                        )
                        durations += 1
                        filled_durations.add(t["id"])
                stats["durations"] += durations
                if durations:
                    updates.append(f"{durations} durations")

            if missing_cover and cover_url:
                path = download_cover(cover_url, rid)
                if path:
                    cursor.execute("UPDATE releases SET cover_path = ? WHERE release_id = ?", (path, rid))
                    stats["covers"] += 1
                    updates.append("cover")
                else:
                    provider_failed = True
                    release_failed = True
                    updates.append("cover download failed (will retry)")
        else:
            stats["no_bandcamp"] += 1
            updates.append("no matching album found")

        track_durations = 0
        for track in tracks_db:
            if track["duration_display"] or track["id"] in filled_durations:
                continue
            try:
                duration = search_track_bandcamp(
                    track["artist"] or release["artist"], track["title"], release["catno"]
                )
            except BandcampRateLimitError as error:
                provider_failed = release_failed = rate_limited = True
                updates.append(f"{track['title'].strip()}: {error}; stopping with progress saved")
                break
            except BandcampError as error:
                provider_failed = True
                release_failed = True
                updates.append(f"{track['title'].strip()}: {error} (will retry)")
                continue
            if duration:
                cursor.execute(
                    "UPDATE tracks SET duration_display = ? WHERE id = ?",
                    (format_duration(duration), track["id"]),
                )
                track_durations += 1
        stats["durations"] += track_durations
        if track_durations:
            updates.append(f"{track_durations} durations from individual tracks")
        if album and not updates:
            updates.append("album found; no matching missing durations" if missing_durations
                           else "album found; no new data")

        if not release_failed:
            mark_workflow_step(conn, rid, "bandcamp")
        conn.commit()
        print(f"{label}: {', '.join(updates)}")
        if rate_limited:
            break

    conn.close()

    print("\n" + "=" * 50)
    print(f"Covers downloaded: {stats['covers']} | durations completed: {stats['durations']}")
    if stats["no_bandcamp"]:
        print(f"Records without a matching Bandcamp album: {stats['no_bandcamp']}.")
    if rate_limited:
        print(f"Bandcamp cooldown: completed updates are saved. Resume with: {command_hint('bandcamp')}")
        print("Use the default command to retry unfinished records without repeating completed attempts.")
    else:
        print(f"Next step: {command_hint('spotify')}  (last backup, optional)")
        print(f"        or: {command_hint('analyze')}  (missing BPMs)")
    return 1 if provider_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

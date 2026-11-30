"""Load label and workflow preferences, credentials, and printer settings."""

import json
import os

from dotenv import load_dotenv

from .paths import PACKAGE_DIR, PROJECT_ROOT
from .profiles import current_profile


def _read_settings(path):
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"Could not read {path.name}: {error}") from error
    if not isinstance(settings, dict):
        raise ValueError(f"{path.name} must contain a JSON object.")
    settings.pop("_comments", None)
    return settings


def load_settings(path):
    defaults = _read_settings(PACKAGE_DIR.parent / "config.example.json")
    settings = defaults | _read_settings(path) if path.exists() else defaults
    unknown = settings.keys() - defaults.keys()
    if unknown:
        raise ValueError(f"Unknown setting in {path.name}: {', '.join(sorted(unknown))}.")
    if settings["label_visual"] not in ("discogs_qr", "artwork"):
        raise ValueError(f'{path.name}: label_visual must be "discogs_qr" or "artwork".')
    if not isinstance(settings["show_styles"], bool):
        raise ValueError(f"{path.name}: show_styles must be true or false.")
    stages = settings["workflow_stages"]
    if not isinstance(stages, list) or not stages or any(
        not isinstance(stage, str) or not stage for stage in stages
    ):
        raise ValueError(f"{path.name}: workflow_stages must be a nonempty array of stage names.")
    return settings


try:
    _settings = load_settings(PROJECT_ROOT / "config.json")
except ValueError as error:
    raise SystemExit(str(error)) from error

LABEL_VISUAL = _settings["label_visual"]
LABEL_SHOW_STYLES = _settings["show_styles"]
WORKFLOW_STAGES = tuple(_settings["workflow_stages"])

# Load variables from the .env file in this directory.
load_dotenv(PROJECT_ROOT / ".env")
ACTIVE_PROFILE = current_profile()

# =========================================================
# 1) PERSONAL DATA (comes from the .env file)
# =========================================================
DISCOGS_USER_TOKEN = (
    os.environ.get("DISCOGS_USER_TOKEN", "") if ACTIVE_PROFILE.id == "mine" else ""
)
DISCOGS_USERNAME = ACTIVE_PROFILE.username
# OPTIONAL. Spotify app (https://developer.spotify.com/dashboard)
# to enrich labels: album cover, missing durations from Discogs, and ISRC.
# Note: new Spotify apps do NOT have BPM access (audio-features blocked since Nov 2024).
SPOTIFY_CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")
# Client-credentials tokens have no user country. Spotify needs an explicit
# market to return only catalog entries that are available to this installation.
SPOTIFY_MARKET = os.environ.get("SPOTIFY_MARKET", "ES").strip().upper() or "ES"

# Your "application" identifier with Discogs. You can leave it as is,
# no registration required.
DISCOGS_USER_AGENT = "VinylLabelPrinter/1.0"

# =========================================================
# 2) PRINTER (Brother QL series)
# =========================================================
# Recommended: QL-800 (faster and better supported). If you bought
# a QL-600 / QL-600B instead, set "QL-600" here — it also works.
PRINTER_MODEL = "QL-800"

# Connection backend. USB usually works fine with "pyusb".
PRINTER_BACKEND = "pyusb"

# Exact printer identifier. Leave as None to have the script search
# for it among connected USB devices. If it fails, run in the terminal:
#   brother_ql discover
# and paste the returned string here, something like:
#   "usb://0x04f9:0x209b/000A1Z123456"
PRINTER_IDENTIFIER = None

# Installed 62mm continuous roll. DK-22205 is black on white; DK-2251 is
# black/red on white and requires a different raster mode even for black-only
# artwork. The printer status packet cannot distinguish these two rolls.
PRINTER_ROLL = "DK-22205"

# =========================================================
# 3) BPM ANALYSIS (analyze_bpm.py)
# =========================================================
# If YouTube enters "confirm you're not a robot" mode (happens when
# downloading many audio files in a row), the script automatically falls back
# to SoundCloud. If you also want YouTube to work immediately, put here
# the browser where you're logged into YouTube so it can use your cookies:
# "chrome", "safari", "firefox", "brave" or "edge".
# (With Safari, Terminal may ask for "Full Disk Access" in System Settings.)
# Empty = disabled.
YOUTUBE_COOKIES_BROWSER = ""

# =========================================================
# 4) LABELS
# =========================================================
# Brother QL printers print on continuous 62mm wide rolls. PRINTER_ROLL above
# selects the matching monochrome or two-color raster mode.
LABEL_WIDTH_MM = 62
LABEL_WIDTH_PX = 696  # printable width in pixels at 300dpi (fixed)

# Folder where generated images will be saved, ready to print.
OUTPUT_DIR = ACTIVE_PROFILE.relative_path("labels_output")

# Folder where downloaded covers are saved (one per record).
COVERS_DIR = ACTIVE_PROFILE.relative_path("covers")

# Font (typeface) to use on labels. If it doesn't exist on your
# computer, the script automatically falls back to a basic font.
# On Mac, a safe option is usually:
FONT_PATH = "/System/Library/Fonts/Supplemental/Arial.ttf"
FONT_PATH_BOLD = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"

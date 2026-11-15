"""Collection profiles, immutable job context, and credential references.

The default profile deliberately keeps the established paths. Friend profiles
live beneath collections/<id>; tokens never belong in their JSON or databases.
"""

import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .paths import PROJECT_ROOT

PROFILE_ENV = "VINYL_LABEL_PROFILE"
DEFAULT_ID = "mine"
KEYCHAIN_SERVICE = "VinylLabelPrinter.Discogs"
_request_profile = ContextVar("collection_profile", default=None)


class ProfileError(ValueError):
    """A profile or its credentials cannot safely be used."""


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    username: str = ""
    token_env: str = ""
    credential: str = "legacy"

    @property
    def root(self):
        return PROJECT_ROOT if self.id == DEFAULT_ID else PROJECT_ROOT / "collections" / self.id

    @property
    def db_path(self):
        return self.root / ("vinyl_labels.db" if self.id == DEFAULT_ID else "collection.db")

    def relative_path(self, name):
        return str((self.root / name).relative_to(PROJECT_ROOT))

    def public_info(self):
        return {"id": self.id, "name": self.name, "username": self.username}


def validate_id(profile_id):
    if not isinstance(profile_id, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", profile_id):
        raise ProfileError("Profile IDs must start with a lowercase letter and use letters, numbers, - or _.")
    return profile_id


def load_profile(profile_id):
    validate_id(profile_id)
    if profile_id == DEFAULT_ID:
        return Profile(DEFAULT_ID, "My collection", os.environ.get("DISCOGS_USERNAME", "").strip())
    root = PROJECT_ROOT / "collections" / profile_id
    if (root.parent.is_symlink() or root.is_symlink()
            or (root / "profile.json").is_symlink() or (root / "collection.db").is_symlink()):
        raise ProfileError("Collection profile directories must not be symbolic links.")
    try:
        data = json.loads((root / "profile.json").read_text(encoding="utf-8"))
        name, username = data["name"], data["username"]
        token_env, credential = data.get("token_env", ""), data["credential"]
        if not all(isinstance(value, str) for value in (name, username, token_env, credential)):
            raise ValueError
        if not name.strip() or not username.strip() or credential not in {"environment", "keychain"}:
            raise ValueError
        if credential == "environment" and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env):
            raise ValueError
    except FileNotFoundError:
        raise ProfileError(f"Unknown profile '{profile_id}'. Use 'profiles add' to create it.") from None
    except (OSError, ValueError, KeyError, TypeError):
        raise ProfileError(f"Invalid profile configuration for '{profile_id}'.") from None
    return Profile(profile_id, name.strip(), username.strip(), token_env, credential)


def list_profiles():
    profiles = [load_profile(DEFAULT_ID)]
    directory = PROJECT_ROOT / "collections"
    if directory.exists():
        for path in sorted(directory.iterdir()):
            if path.is_dir() and (path / "profile.json").exists():
                profiles.append(load_profile(path.name))
    return profiles


def current_profile():
    return _request_profile.get() or load_profile(os.environ.get(PROFILE_ENV, DEFAULT_ID))


def request_profile():
    """An explicit context overrides module paths only inside the current task/thread."""
    return _request_profile.get()


def command_hint(command):
    profile = current_profile()
    option = f" --profile {profile.id}" if profile.id != DEFAULT_ID else ""
    return f"python -m vinyl_labels{option} {command}"


def make_hint(target):
    profile = current_profile()
    option = f" profile={profile.id}" if profile.id != DEFAULT_ID else ""
    return f"make {target}{option}"


@contextmanager
def use_profile(profile):
    token = _request_profile.set(profile)
    try:
        yield profile
    finally:
        _request_profile.reset(token)


def read_token(profile):
    if profile.credential == "environment":
        token = os.environ.get(profile.token_env, "").strip()
        if not token:
            raise ProfileError(f"Set {profile.token_env} in .env or the environment for '{profile.id}'.")
        return token
    if profile.credential == "keychain" and sys.platform == "darwin":
        result = subprocess.run(
            ["security", "find-generic-password", "-s", KEYCHAIN_SERVICE,
             "-a", f"{PROJECT_ROOT.resolve()}:{profile.id}", "-w"],
            capture_output=True, text=True, check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    raise ProfileError(f"No Discogs token available for '{profile.id}'. Use 'profiles token {profile.id}'.")


def store_token(profile_id, token):
    if sys.platform != "darwin":
        raise ProfileError("Use --token-env with an environment variable on this platform.")
    result = subprocess.run(
        ["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE,
         "-a", f"{PROJECT_ROOT.resolve()}:{profile_id}", "-w", token],
        capture_output=True, text=True, check=False,
    )
    if result.returncode:
        raise ProfileError("Could not save the token in macOS Keychain. Try --token-env instead.")


def verify_token(token, username):
    if not token:
        raise ProfileError("The Discogs token must not be empty.")
    import discogs_client

    from . import config

    try:
        identity = discogs_client.Client(config.DISCOGS_USER_AGENT, user_token=token).identity()
        actual = identity.username
    except Exception:
        # Provider errors can include request details. Never echo credentials.
        raise ProfileError("Could not verify the Discogs token. Check the token and connection.") from None
    if actual.casefold() != username.casefold():
        raise ProfileError(f"Token belongs to '{actual}', but this collection belongs to '{username}'.")
    return actual

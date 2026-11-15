"""Create and inspect collections without storing tokens in collection files."""

import argparse
import getpass
import json
import os
import re

from dotenv import load_dotenv

from vinyl_labels.paths import PROJECT_ROOT
from vinyl_labels.profiles import (
    DEFAULT_ID,
    Profile,
    ProfileError,
    list_profiles,
    load_profile,
    read_token,
    store_token,
    validate_id,
    verify_token,
)


def main(arguments=None):
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(description="Manage separate Discogs collections.")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list", help="list collections (never displays tokens)")
    add = commands.add_parser("add", help="verify and add a friend's collection")
    add.add_argument("id", help="short collection ID, e.g. alex")
    add.add_argument("--name", required=True, help="display name")
    add.add_argument("--username", required=True, help="Discogs collection owner")
    add.add_argument("--token-env", help="environment variable holding the token; otherwise use macOS Keychain")
    token = commands.add_parser("token", help="replace a Keychain token after verifying its owner")
    token.add_argument("id")
    args = parser.parse_args(arguments)
    try:
        if args.action == "list":
            for profile in list_profiles():
                print(f"{profile.id:16} {profile.name} — Discogs: {profile.username or 'bound on first fetch'}")
            return 0
        validate_id(args.id)
        if args.action == "token":
            profile = load_profile(args.id)
            if profile.credential != "keychain":
                raise ProfileError("This profile uses an environment token; update that variable instead.")
            secret = getpass.getpass(f"New Discogs token for {profile.username}: ").strip()
            verify_token(secret, profile.username)
            store_token(profile.id, secret)
            print(f"Updated credentials for {profile.name} ({profile.id}).")
            return 0
        if args.id == DEFAULT_ID:
            raise ProfileError("'mine' is reserved for your existing collection and .env credentials.")
        if not args.name.strip() or not args.username.strip():
            raise ProfileError("Name and Discogs username must not be empty.")
        profile = Profile(
            args.id, args.name.strip(), args.username.strip(), args.token_env or "",
            "environment" if args.token_env else "keychain",
        )
        if profile.root.exists():
            raise ProfileError(f"Profile directory '{args.id}' already exists; it was left untouched.")
        if args.token_env:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", args.token_env):
                raise ProfileError("--token-env must be an environment variable name.")
            secret = read_token(profile)
        else:
            secret = getpass.getpass(f"Discogs token for {profile.username} (saved in Keychain): ").strip()
        verify_token(secret, profile.username)
        if profile.root.parent.is_symlink():
            raise ProfileError("The collections directory must not be a symbolic link.")
        profile.root.mkdir(parents=True, mode=0o700, exist_ok=False)
        try:
            if not args.token_env:
                store_token(profile.id, secret)
            path = profile.root / "profile.json"
            with path.open("x", encoding="utf-8") as handle:
                os.chmod(path, 0o600)
                json.dump({
                    "name": profile.name, "username": profile.username,
                    "credential": profile.credential, "token_env": profile.token_env,
                }, handle, indent=2)
                handle.write("\n")
        except Exception:
            # Only this freshly created directory can be removed here.
            (profile.root / "profile.json").unlink(missing_ok=True)
            profile.root.rmdir()
            raise
        print(f"Verified and added {profile.name} ({profile.id}) — Discogs: {profile.username}")
        print(f"Next: python -m vinyl_labels --profile {profile.id} workflow")
        return 0
    except (ProfileError, OSError) as error:
        print(f"Collection setup failed: {error}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

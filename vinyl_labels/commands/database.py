"""Create, list, and restore collection database snapshots."""

import argparse
import sqlite3

from vinyl_labels.db import backup_database, list_backups, restore_database
from vinyl_labels.profiles import ProfileError


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    backup = commands.add_parser("backup", help="create a consistent SQLite snapshot")
    backup.add_argument("--output-dir", help="save outside the default backups directory")
    backup.add_argument("--list", action="store_true", help="list available snapshots")
    restore = commands.add_parser("restore", help="restore a snapshot after making a safety backup")
    restore.add_argument("file", help="snapshot path")
    restore.add_argument("--allow-legacy", action="store_true", help="trust an old default-collection snapshot without owner metadata")
    args = parser.parse_args(arguments)
    try:
        if args.action == "backup":
            if args.list:
                backups = list_backups(args.output_dir)
                for path in backups:
                    print(path)
                if not backups:
                    print("No database backups found.")
            else:
                print(f"Backup created: {backup_database(args.output_dir)}")
        else:
            safety = restore_database(args.file, allow_legacy=args.allow_legacy)
            print(f"Database restored from: {args.file}")
            if safety:
                print(f"Previous database saved: {safety}")
            print("Restart the editor and run render before printing pending labels.")
        return 0
    except (OSError, ValueError, sqlite3.Error, ProfileError) as error:
        print(f"Database operation failed: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

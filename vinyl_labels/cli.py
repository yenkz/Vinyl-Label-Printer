"""One predictable command-line front door for the project scripts."""

import argparse
import os
import subprocess
import sys

from .paths import PROJECT_ROOT
from .profiles import PROFILE_ENV, ProfileError, current_profile, load_profile

COMMANDS = {
    "fetch": "vinyl_labels.commands.fetch_discogs",
    "beatport": "vinyl_labels.commands.enrich_beatport",
    "bandcamp": "vinyl_labels.commands.enrich_bandcamp",
    "spotify": "vinyl_labels.commands.enrich_spotify",
    "analyze": "vinyl_labels.commands.analyze_bpm",
    "audit": "vinyl_labels.commands.audit_bpm",
    "edit": "vinyl_labels.commands.edit_bpm",
    "export": "vinyl_labels.commands.bpm_manual",
    "import": "vinyl_labels.commands.bpm_manual",
    "render": "vinyl_labels.commands.render_labels",
    "print": "vinyl_labels.commands.print_labels",
    "profiles": "vinyl_labels.commands.profiles",
    "backup": "vinyl_labels.commands.database",
    "restore": "vinyl_labels.commands.database",
}

WORKFLOW_ORDER = (
    "fetch", "beatport", "bandcamp", "spotify", "analyze", "edit",
    "render", "print-test", "print",
)


def run(command, arguments=(), profile=None):
    """Run one existing command with this interpreter and return its status."""
    module = COMMANDS[command]
    extra = list(arguments)
    if command in {"export", "import", "backup", "restore"}:
        extra.insert(0, command)
    return subprocess.run(
        [sys.executable, "-m", module, *extra],
        cwd=PROJECT_ROOT,
        check=False,
        env={**os.environ, PROFILE_ENV: (profile or current_profile()).id},
    ).returncode


def run_workflow(arguments, profile=None):
    parser = argparse.ArgumentParser(
        prog="python -m vinyl_labels workflow",
        description="Run selected label stages in pipeline order.",
    )
    parser.add_argument(
        "--steps",
        help=f"comma-separated stages (overrides config.json): {', '.join(WORKFLOW_ORDER)}",
    )
    parser.add_argument("--all", action="store_true", help="revisit the full collection")
    parser.add_argument("--limit", type=int, help="maximum tracks for Beatport/audio stages")
    parser.add_argument("--pace", type=float, help="seconds between audio-analysis tracks")
    parser.add_argument("--skip-spotify", action="store_true")
    parser.add_argument("--skip-analyze", action="store_true")
    args = parser.parse_args(arguments)
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer")
    if args.pace is not None and args.pace < 0:
        parser.error("--pace must be zero or more seconds")

    from .config import WORKFLOW_STAGES

    selected = [step.strip() for step in args.steps.split(",")] if args.steps is not None else WORKFLOW_STAGES
    source = "--steps" if args.steps is not None else "config.json"
    for step in selected:
        if step not in WORKFLOW_ORDER:
            parser.error(f"{source}: unknown stage {step!r}. Choose from {', '.join(WORKFLOW_ORDER)}.")
    skipped = set()
    if args.skip_spotify:
        skipped.add("spotify")
    if args.skip_analyze:
        skipped.add("analyze")
    steps = [step for step in WORKFLOW_ORDER if step in selected and step not in skipped]
    if not steps:
        parser.error("choose at least one workflow stage after applying skip flags")

    common = ["--all"] if args.all else []
    limited = ([str(args.limit)] if args.limit else []) + common
    pace = ["--pace", str(args.pace)] if args.pace is not None else []
    stage_arguments = {
        "beatport": limited,
        "analyze": limited + pace,
        "edit": ["--finish-review"],
        "print-test": ["--test"],
        "print": [],
    }
    print(f"Workflow: {' → '.join(steps)}", flush=True)
    for step in steps:
        print(f"\n==> {step}", flush=True)
        command = "print" if step == "print-test" else step
        stage_args = stage_arguments.get(step, common)
        status = run(command, stage_args, profile=profile) if profile else run(command, stage_args)
        if status:
            print(f"Workflow stopped: {step} exited with status {status}.", file=sys.stderr)
            return status
    return 0


def run_checks():
    """Run the same lint and test gates used by Make and CI."""
    commands = (
        [sys.executable, "-m", "ruff", "check", "."],
        [sys.executable, "-m", "unittest", "discover", "-v"],
    )
    for command in commands:
        status = subprocess.run(command, cwd=PROJECT_ROOT, check=False).returncode
        if status:
            return status
    return 0


def main(arguments=None):
    parser = argparse.ArgumentParser(
        prog="python -m vinyl_labels",
        description="Manage a Discogs-backed vinyl label workflow.",
    )
    choices = sorted([*COMMANDS, "workflow", "check"])
    parser.add_argument("--profile", help="collection ID (default: mine); place before the command")
    parser.add_argument("command", choices=choices)
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(arguments)

    try:
        profile = load_profile(args.profile) if args.profile is not None else current_profile()
    except ProfileError as error:
        parser.error(str(error))

    if args.command == "workflow":
        print(f"Collection: {profile.name} ({profile.id})", flush=True)
        return run_workflow(args.arguments, profile=profile)
    if args.command == "check":
        return run_checks()
    print(f"Collection: {profile.name} ({profile.id})", flush=True)
    return run(args.command, args.arguments, profile=profile)

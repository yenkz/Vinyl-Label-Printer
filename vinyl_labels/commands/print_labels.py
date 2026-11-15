"""
print_labels.py — STEP 8

Takes the images in labels_output/ and sends them to print, one by one,
to your Brother QL printer connected via USB.

The print setup follows the Brother P-touch template
"Fantastic Man - The Axis of People.lbx": 62mm continuous media, artwork
rotated 270 degrees and fitted to the 696-dot printable width, error-diffusion
monochrome artwork, and automatic cutting. Both DK-22205 monochrome and
DK-2251 black/red rolls are supported; ``config.PRINTER_ROLL`` must match the
installed roll.

After each USB job, confirm that the physical label printed and cut completely,
or choose 'a' to automatically answer yes for the rest of this run. Confirmed
labels are moved to labels_output/printed/ and skipped next time.
If you want to reprint one, move it back to
labels_output/ and run this again (or force a fresh canonical copy with
python -m vinyl_labels render FILTER --all).

Batch mode sends every pending label without pausing between confirmations.
After the run, enter how many labels completed in order; only those are marked
as printed.

How to run it:
    python -m vinyl_labels print            # print all pending
    python -m vinyl_labels print aphex      # filter pending labels
    python -m vinyl_labels print --test     # test mode: shows what would print and
                                      # how long, without printer and without
                                      # wasting a label (can combine with filter)
    python -m vinyl_labels print --batch    # print continuously; confirm once

Before running it for the first time:
  - Connect the printer via USB, powered on with the 62mm continuous
    roll loaded.
  - If your printer has "Editor Lite" mode (QL-600B, QL-700...),
    disable it (hold the button until the light goes off),
    because it blocks USB printing.
"""

import argparse
import time
from pathlib import Path

from brother_ql import BrotherQLRaster
from brother_ql.backends.helpers import discover, get_printer, get_status, send
from brother_ql.conversion import convert
from PIL import Image

from vinyl_labels import config
from vinyl_labels.db import get_connection, init_db
from vinyl_labels.locking import artifact_lock
from vinyl_labels.paths import project_path
from vinyl_labels.profiles import command_hint, current_profile, make_hint

from .render_labels import (
    file_name,
    load_fonts,
    release_id_from_path,
    render_release,
    same_image,
    unique_artifact_path,
)

OUTPUT_DIR = project_path(config.OUTPUT_DIR)
PRINTED_DIR = OUTPUT_DIR / "printed"

# Settings copied from "Fantastic Man - The Axis of People.lbx". Rotate the
# landscape artwork into portrait orientation, fit it across the roll, and let
# brother_ql add the standard 35-dot feed margin (about 3mm).
PRINT_ROTATION = 270
PRINTABLE_WIDTH_PX = 696
FEED_MARGIN_PX = 35
CUT_SETTLE_SECONDS = 1.0
EXPECTED_MEDIA_WIDTH_MM = 62
EXPECTED_MEDIA_TYPE = "Continuous length tape"
EXPECTED_MEDIA_CATEGORY = "DK"
ROLL_SETTINGS = {
    "DK-22205": {
        "label": "62",
        "red": False,
        "description": "DK-22205 black on white",
        "speed_mm_s": 148,
    },
    "DK-2251": {
        "label": "62red",
        "red": True,
        "description": "DK-2251 black/red on white",
        "speed_mm_s": 24,
    },
}


def configured_roll():
    """Return raster settings for the explicitly configured physical roll."""
    try:
        return ROLL_SETTINGS[config.PRINTER_ROLL]
    except KeyError as error:
        supported = ", ".join(ROLL_SETTINGS)
        raise ValueError(
            f"Unsupported PRINTER_ROLL {config.PRINTER_ROLL!r}; choose {supported}."
        ) from error

def estimated_length_mm(img):
    """Physical roll length after rotating and fitting the artwork."""
    rotated_width, rotated_height = img.height, img.width
    scaled_height = round(rotated_height * PRINTABLE_WIDTH_PX / rotated_width)
    return round((scaled_height + FEED_MARGIN_PX) / 11.81)


def print_wait_seconds(length_mm):
    """Conservative time for the configured roll's printing plus its cut."""
    return length_mm / configured_roll()["speed_mm_s"] + CUT_SETTLE_SECONDS


def prepare_for_print(img):
    """Applies the LBX portrait rotation, width fit, and error diffusion.

    Dither explicitly first so monochrome and two-color conversion produce the
    same black artwork; brother_ql ignores its ``dither`` option in red mode.
    """
    prepared = img.rotate(PRINT_ROTATION, expand=True)
    if prepared.width != PRINTABLE_WIDTH_PX:
        height = int(PRINTABLE_WIDTH_PX / prepared.width * prepared.height)
        prepared = prepared.resize(
            (PRINTABLE_WIDTH_PX, height),
            Image.Resampling.LANCZOS,
        )
    return (
        prepared.convert("L")
        .convert("1", dither=Image.Dither.FLOYDSTEINBERG)
        .convert("RGB")
    )


def validated_images(paths):
    """Splits paths into (printable, blocked), rejecting stale/duplicate IDs."""
    init_db()
    conn = get_connection()
    printable = []
    blocked = []
    by_release = {}
    for path in paths:
        release_id = release_id_from_path(path)
        if release_id is None:
            blocked.append(path)
            continue
        by_release.setdefault(release_id, []).append(path)

    for release_id, release_paths in by_release.items():
        # Never guess which copy to print. A normal render archives superseded
        # names; if copies remain, stopping both is safer than printing twice.
        if len(release_paths) != 1:
            blocked.extend(release_paths)
            continue

        path = release_paths[0]
        release = conn.execute(
            "SELECT * FROM releases WHERE release_id = ?", (release_id,)
        ).fetchone()
        # A corrected artist/title creates a new canonical filename. Block the
        # older pending artifact even if its tracks are still fully validated.
        if release is None or path.name != file_name(release):
            blocked.append(path)
            continue
        row = conn.execute(
            "SELECT COUNT(*) AS total,"
            "       SUM(CASE WHEN (bpm IS NOT NULL AND bpm_verified = 1)"
            " OR (bpm IS NULL AND bpm_unknown_approved = 1) THEN 1 ELSE 0 END) AS valid"
            " FROM tracks WHERE release_id = ?",
            (release_id,),
        ).fetchone()
        if row["total"] and row["valid"] == row["total"]:
            tracks = conn.execute(
                "SELECT * FROM tracks WHERE release_id = ? ORDER BY sort_order, id",
                (release_id,),
            ).fetchall()
            if same_image(render_release(release, tracks, *load_fonts()), path):
                printable.append(path)
            else:
                blocked.append(path)
        else:
            blocked.append(path)
    conn.close()
    return printable, blocked


def move_to_printed(path, printed_dir=PRINTED_DIR):
    """Moves a confirmed label without overwriting earlier print history."""
    printed_dir = Path(printed_dir)
    printed_dir.mkdir(exist_ok=True)
    destination = unique_artifact_path(printed_dir, Path(path).name)
    Path(path).rename(destination)
    return destination


def find_printer():
    """Returns the printer identifier: the configured one if defined,
    or the first Brother device found via USB."""
    if config.PRINTER_IDENTIFIER:
        return config.PRINTER_IDENTIFIER

    try:
        devices = discover(backend_identifier=config.PRINTER_BACKEND)
    except Exception as e:
        print(f"Couldn't search for printers via USB: {e}")
        devices = []

    if not devices:
        print(
            "\nNo printer found connected.\n"
            "Check that it's plugged in and powered on. If it still doesn't appear,\n"
            "run in the terminal:  brother_ql discover\n"
            "and paste the identifier in vinyl_labels/config.py (PRINTER_IDENTIFIER)."
        )
        return None

    identifier = devices[0]["identifier"]
    print(f"Printer detected: {identifier}\n")
    return identifier


def read_printer_status(printer_identifier):
    """Asks the printer which model, roll, and error state it sees."""
    printer = get_printer(
        printer_identifier=printer_identifier,
        backend_identifier=config.PRINTER_BACKEND,
    )
    try:
        return get_status(printer)
    finally:
        printer.dispose()


def media_description(status):
    """Human-readable media description from a Brother status packet."""
    width = status.get("media_width", 0)
    length = status.get("media_length", 0)
    media_type = status.get("media_type", "unknown media")
    size = f"{width}mm"
    if length:
        size += f" x {length}mm"
    return f"{size} {media_type.lower()}"


def printer_preflight_problems(status):
    """Returns reasons why sending a 62mm continuous-roll job is unsafe."""
    problems = []
    errors = status.get("errors") or []
    if errors:
        problems.append("Printer error: " + "; ".join(errors))
    elif status.get("status_type") == "Error occurred":
        problems.append("Printer reports an unspecified error from the previous job.")

    model = status.get("model")
    if model not in (config.PRINTER_MODEL, "Unknown"):
        problems.append(
            f"Configured for {config.PRINTER_MODEL}, but the connected printer "
            f"reports itself as {model}."
        )

    if (
        status.get("media_category") != EXPECTED_MEDIA_CATEGORY
        or status.get("media_type") != EXPECTED_MEDIA_TYPE
        or status.get("media_width") != EXPECTED_MEDIA_WIDTH_MM
        or status.get("media_length") != 0
    ):
        roll = configured_roll()["description"]
        problems.append(
            f"Wrong roll: this job requires a 62mm continuous DK roll "
            f"({roll}), but the printer reports {media_description(status)}."
        )
    return problems


def show_preflight(printer_identifier):
    """Checks the printer and loaded roll, returning True only when ready."""
    try:
        status = read_printer_status(printer_identifier)
    except Exception as e:
        print(
            "Couldn't read the printer status, so no job was sent. "
            f"Power-cycle/reconnect it and retry. ({e})"
        )
        return False

    problems = printer_preflight_problems(status)
    if problems:
        print("Printer is not ready; no job was sent:")
        for problem in problems:
            print(f"  - {problem}")
        print(
            "Open the roll compartment, seat the roll and its leading edge, "
            "then close the cover firmly and retry."
        )
        return False

    roll = configured_roll()["description"]
    print(
        f"Printer ready: {status.get('model', config.PRINTER_MODEL)}, "
        f"{media_description(status)}; using {roll} mode.\n"
    )
    return True


def confirm_batch(sent_paths):
    """Marks the successfully completed prefix of a continuous batch."""
    if not sent_paths:
        return 0

    total = len(sent_paths)
    while True:
        response = input(
            f"\nHow many of the {total} sent labels printed and cut completely "
            f"in order? (0-{total}, or 'all'): "
        ).strip().lower()
        if response == "all":
            completed = total
            break
        try:
            completed = int(response)
        except ValueError:
            completed = -1
        if 0 <= completed <= total:
            break
        print(f"Please enter a number from 0 to {total}, or 'all'.")

    for path in sent_paths[:completed]:
        move_to_printed(path)

    if completed:
        print(f"Marked the first {completed} label(s) as printed.")
    if completed < total:
        print(f"Kept {total - completed} sent but unconfirmed label(s) pending.")
    return completed


def parse_arguments(arguments=None):
    parser = argparse.ArgumentParser(
        prog="python -m vinyl_labels print",
        description="Print pending validated labels.",
    )
    parser.add_argument("filter", nargs="?", help="filename text to match")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--test", action="store_true", help="convert and estimate without printing")
    mode.add_argument("--batch", action="store_true", help="send continuously, confirm once")
    return parser.parse_args(arguments)


@artifact_lock
def main(arguments=None):
    args = parse_arguments(arguments)
    profile = current_profile()
    print(f"Collection: {profile.name} ({profile.id})")
    test_mode = args.test
    batch_mode = args.batch
    yes_to_all = False
    filter_str = (args.filter or "").lower()

    pending = sorted(p for p in OUTPUT_DIR.glob("*.png") if filter_str in p.name.lower())
    images, blocked = validated_images(pending)

    if blocked:
        print(
            f"Skipping {len(blocked)} unsafe pending label(s): each label must "
            "have a current release filename, a unique release ID, and every "
            f"BPM validated or explicitly approved as unknown. Run `{make_hint('render')}` after any metadata change."
        )

    if not images:
        if blocked:
            print("No current, uniquely identified, fully approved labels are ready to print.")
        elif filter_str:
            print(f"No pending labels containing '{filter_str}'.")
        else:
            print(f"No pending labels in {OUTPUT_DIR}/.")
        print(f"Already printed ones are in {PRINTED_DIR}/. To reprint,")
        print(f"run {command_hint('render FILTER --all')} (or move it back);")
        print(f"to generate new ones normally run: {command_hint('render')}")
        return 0

    if test_mode:
        print(f"TEST MODE: {len(images)} pending labels. Nothing prints.\n")
    else:
        print(f"Found {len(images)} labels to print.\n")

        printer_identifier = find_printer()
        if printer_identifier is None:
            return 1
        if not show_preflight(printer_identifier):
            return 1

        if batch_mode:
            prompt = (
                f"Print all {len(images)} labels for {profile.name} ({profile.id}) continuously now? "
                "There will be no pauses. (y/n): "
            )
        else:
            prompt = (
                f"Print the {len(images)} labels for {profile.name} ({profile.id}) now? "
                "(y = yes / a = yes to all / n = cancel): "
            )
        response = input(prompt).strip().lower()
        if response != "y" and not (response == "a" and not batch_mode):
            print("Cancelled. Nothing printed.")
            return 0
        yes_to_all = response == "a"
        if yes_to_all:
            print("Yes to all: automatically confirming labels for this run.\n")

        PRINTED_DIR.mkdir(exist_ok=True)

    printed = 0
    operational_failed = False
    sent_paths = []
    total_length_mm = 0
    for i, path in enumerate(images, start=1):
        try:
            # User edits may have happened during the initial confirmation prompt.
            current, _blocked = validated_images([path])
            if not current:
                raise RuntimeError("Label changed or became stale; render it again before printing")
            with Image.open(path) as img:
                img.load()
                # Estimate after applying the same portrait rotation, width
                # fit, and feed margin used for the real print below.
                length_mm = estimated_length_mm(img)
                print_img = prepare_for_print(img)
            total_length_mm += length_mm

            if test_mode:
                print(f"[{i}/{len(images)}] {path.name}  ({length_mm}mm of roll)")
            else:
                print(f"[{i}/{len(images)}] Printing {path.name}...")

            # The raster object accumulates instructions, so we use
            # a new one for each label.
            qlr = BrotherQLRaster(config.PRINTER_MODEL)
            roll = configured_roll()
            instructions = convert(
                qlr,
                [print_img],
                label=roll["label"],
                rotate=0,  # rendered image is already oriented across the roll
                red=roll["red"],
                hq=not roll["red"],  # the quality flag is invalid in two-color mode
                cut=True,
            )

            if test_mode:
                # Up to here we validate that the label converts correctly
                # to the printer format; we just need to send it.
                continue

            # QL-800 + pyusb on macOS often does not return the optional status
            # packets expected by brother_ql's blocking mode. A successful USB
            # write only means the job reached the device; it does not prove
            # that the physical label printed completely. Keep the PNG pending
            # until confirmed below, unless the user opted into yes to all.
            status = send(
                instructions=instructions,
                printer_identifier=printer_identifier,
                backend_identifier=config.PRINTER_BACKEND,
                blocking=False,
            )
            if status.get("outcome") != "sent":
                raise RuntimeError(f"printer did not accept the job: {status}")
            if batch_mode:
                sent_paths.append(path)

            # Waiting for the physical length plus the cut prevents a batch
            # from writing the next job while this one is still printing.
            time.sleep(print_wait_seconds(length_mm))

            # Do not explicitly request status here. The QL-800 raster command
            # reference forbids sending any command (including ESC i S) between
            # transmitting print data and receiving its automatic completion
            # status. With a non-blocking USB backend we cannot reliably consume
            # that notification, so physical confirmation below is the safe
            # completion signal.

            if batch_mode:
                print("   Sent; continuing with the batch.")
                continue

            confirmation = "y" if yes_to_all else None
            while confirmation is None:
                confirmation = input(
                    "   Did it print and cut completely? "
                    "(y = confirm / a = yes to all / n = keep pending / q = stop): "
                ).strip().lower()
                if confirmation == "a":
                    yes_to_all = True
                    confirmation = "y"
                    print("   Yes to all: automatically confirming labels for this run.")
                elif confirmation not in {"y", "n", "q"}:
                    confirmation = None
                    print("   Please enter y, a, n, or q.")
        except KeyboardInterrupt:
            print(
                "\nStopped. The current label stayed pending because its "
                "physical print was not confirmed."
            )
            break
        except EOFError:
            print(
                "\nNo confirmation received. The current label stayed pending; "
                "stopping safely."
            )
            break
        except Exception as e:
            operational_failed = True
            print(f"   -> Error with this label: {e}")
            if not test_mode:
                print("   Stopping before another job is sent to the printer.")
                break
            continue

        if batch_mode:
            continue
        elif confirmation == "y":
            move_to_printed(path)
            printed += 1
            print(f"   Confirmed; moved to {PRINTED_DIR}/.")
        elif confirmation == "n":
            print(f"   Not confirmed; kept in {OUTPUT_DIR}/ for retry.")
        else:
            print("   Not confirmed; kept pending. Stopped before the next label.")
            break

    if test_mode:
        print(f"\nIn total about {total_length_mm / 10:.0f}cm of roll would be used.")
        print(f"To actually print: {command_hint('print')}")
    else:
        if batch_mode:
            try:
                printed = confirm_batch(sent_paths)
            except (EOFError, KeyboardInterrupt):
                print(
                    "\nNo batch confirmation received. All sent labels stayed "
                    "pending for safe retry."
                )
        print(f"\nDone. {printed} of {len(images)} labels confirmed printed.")
        if printed < len(images):
            print(f"Failed or unconfirmed labels stayed in {OUTPUT_DIR}/ to retry.")
    return int(operational_failed)


if __name__ == "__main__":
    raise SystemExit(main())

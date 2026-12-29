"""Entrypoint for the predicted-crypto-week-02 sandbox run.

The race itself is traded live by bot.py, the ZEC frog-hold bot: gross
4.0x long ZEC-PERP.HYPERLIQUID while EMA(12h) stays above EMA(48h),
bank-lock at +8% equity, stop at -4%, flatten on a trend break. That bot
runs on the entrant's machine with environment-only credentials, so the
sandbox never sees a key and never places an order.

What the sandbox must produce is the bind-by-receipt record, PREDICTED.json,
which ties this repository to the predicted.gg agent that is racing. This
program therefore does exactly one deterministic thing: it reads
PREDICTED.json from the bot directory and writes the identical bytes to
the output directory. No re-serialisation, no trailing newline added, no
network, no clock, no randomness -- the same input file always yields a
byte-identical output file.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Environment overrides exist so the entrypoint can be exercised locally
# with scratch directories; in the sandbox both variables are unset and
# the defaults below are the paths the harness mounts.
BOT_DIR_ENV = "MAKEFUN_BOT_DIR"
OUTPUT_DIR_ENV = "MAKEFUN_OUTPUT_DIR"
DEFAULT_BOT_DIR = "/bot"
DEFAULT_OUTPUT_DIR = "/output"
RECORD_NAME = "PREDICTED.json"


def resolve_directories() -> tuple[Path, Path]:
    """Return (source directory, output directory) for the record copy."""
    source_dir = Path(os.environ.get(BOT_DIR_ENV, DEFAULT_BOT_DIR))
    output_dir = Path(os.environ.get(OUTPUT_DIR_ENV, DEFAULT_OUTPUT_DIR))
    return source_dir, output_dir


def copy_record(source_dir: Path, output_dir: Path) -> Path:
    """Copy PREDICTED.json byte for byte and return the written path.

    Reading and writing raw bytes (rather than parsing JSON) is deliberate:
    the receipt inside the record is signed over its exact content, so the
    output must be the input unchanged, not a reformatted equivalent.
    """
    record_bytes = (source_dir / RECORD_NAME).read_bytes()
    output_dir.mkdir(parents=True, exist_ok=True)
    written_path = output_dir / RECORD_NAME
    written_path.write_bytes(record_bytes)
    return written_path


def main() -> int:
    source_dir, output_dir = resolve_directories()
    try:
        copy_record(source_dir, output_dir)
    except OSError as exc:
        # A missing or unreadable record is a hard failure: exiting 0 with
        # no output would look like a successful run that bound nothing.
        print(
            f"{RECORD_NAME} could not be copied from {source_dir}: {exc}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

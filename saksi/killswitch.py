"""Kill switch: a STOP file in the working directory.

One file, one action, no negotiation. The agent loop checks for a file
named ``STOP`` in the working directory before every tool call and between
loop steps. When it is present:

* no new tool call is started,
* the run closes cleanly,
* a ``halted`` trace entry is written (reason + timestamp),
* ``status.json`` becomes ``stopped``.

Removing the STOP file does NOT resume the halted run; a new run must be
started explicitly. The same closing path is used for the dead-man budget
(max steps / max wall-clock time), so a runaway run stops itself.

Helpers
-------
* ``create_stop_file`` -- the ``saksi-stop`` console entry point and the
  logic behind the ``--create-stop`` CLI flag and the ``saksi-stop`` script.
"""

from __future__ import annotations

import sys
from pathlib import Path

STOP_FILENAME = "STOP"


def stop_file_path(workdir: str | Path | None = None) -> Path:
    """Absolute path of the STOP file for a working directory (cwd by default)."""
    base = Path(workdir) if workdir is not None else Path.cwd()
    return base / STOP_FILENAME


def is_stopped(workdir: str | Path | None = None) -> bool:
    """True when a STOP file exists in the working directory."""
    return stop_file_path(workdir).exists()


def create_stop_file(workdir: str | Path | None = None) -> Path:
    """Create the STOP file. Idempotent; safe to call twice."""
    path = stop_file_path(workdir)
    path.touch(exist_ok=True)
    return path


def remove_stop_file(workdir: str | Path | None = None) -> bool:
    """Remove the STOP file. Returns True when a file was actually removed."""
    path = stop_file_path(workdir)
    if path.exists():
        path.unlink()
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    """``saksi-stop`` console entry point: create STOP in the cwd."""
    path = create_stop_file()
    print(f"STOP file created: {path}")
    print("Any running SAKSI agent in this directory will halt before its "
          "next tool call.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

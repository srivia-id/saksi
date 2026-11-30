"""Pre-commit secret scan: refuse secrets before they reach the repo.

Usage:
    python3 scripts/scan_secrets.py [--staged] [PATH ...]

* ``--staged`` — scan only files staged in git (what the pre-commit
  hook uses: ``git diff --cached --name-only -z``).
* no arguments — scan every tracked file in the repo.
* explicit paths — scan exactly those files.

Findings use ``guardrails.scan_for_secrets``; the printed match is
already truncated to 40 characters by the scanner, and no file content
is ever printed. Exit 0 when clean, 1 when any finding exists, 2 on
usage errors. Binary files (NUL byte in the first 8 KiB) are skipped.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from saksi import guardrails  # noqa: E402


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return b"\x00" in handle.read(8192)
    except OSError:
        return True


def scan_file(path: Path) -> list[dict]:
    """Secret-scan one file. Returns findings (empty = clean)."""
    if not path.is_file() or _is_binary(path):
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return guardrails.scan_for_secrets(text)


def _repo_root() -> Path:
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise SystemExit("scan_secrets: not inside a git repository")
    return Path(result.stdout.strip())


def _staged_files(root: Path) -> list[Path]:
    result = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "-z"],
        cwd=root, capture_output=True, check=False)
    if result.returncode != 0:
        raise SystemExit("scan_secrets: could not list staged files")
    names = [n for n in result.stdout.decode("utf-8", errors="replace")
             .split("\x00") if n]
    return [root / name for name in names]


def _tracked_files(root: Path) -> list[Path]:
    """Tracked files plus untracked, non-ignored files (new files that
    are about to be committed must be scanned too)."""
    names: list[str] = []
    for args in (["git", "ls-files", "-z"],
                 ["git", "ls-files", "--others", "--exclude-standard", "-z"]):
        result = subprocess.run(args, cwd=root, capture_output=True,
                                check=False)
        if result.returncode != 0:
            raise SystemExit("scan_secrets: could not list repo files")
        names.extend(n for n in result.stdout.decode("utf-8", errors="replace")
                     .split("\x00") if n)
    return [root / name for name in sorted(set(names))]


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    staged = "--staged" in args
    args = [a for a in args if a != "--staged"]
    if staged and args:
        print("scan_secrets: --staged takes no paths", file=sys.stderr)
        return 2
    root = _repo_root()
    if staged:
        files = _staged_files(root)
    elif args:
        files = [Path(a) if Path(a).is_absolute() else root / a
                 for a in args]
    else:
        files = _tracked_files(root)
    findings_total = 0
    for path in files:
        findings = scan_file(path)
        for finding in findings:
            findings_total += 1
            print(f"{path.relative_to(root) if path.is_relative_to(root) else path}: "
                  f"{finding['kind']}: {finding['match']}")
    if findings_total:
        print(f"scan_secrets: BLOCKED — {findings_total} secret-like "
              f"finding(s). Remove the secret (keys live only in .env, "
              f"never in the repo) and stage again.", file=sys.stderr)
        return 1
    print(f"scan_secrets: clean ({len(files)} file(s) scanned)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

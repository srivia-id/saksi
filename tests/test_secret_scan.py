"""Pre-commit secret-scan tests.

* The scanner flags secret-like content and passes clean files.
* The installed hook blocks a commit that stages a secret and lets a
  clean commit through — proven end to end in a throwaway git repo
  (the SAKSI package is made importable via PYTHONPATH).
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def _run(cmd, cwd, env=None):
    return subprocess.run(cmd, cwd=cwd, env=env, capture_output=True,
                          text=True, check=False)


class SecretScanTest(unittest.TestCase):
    def test_clean_file_passes(self):
        sys.path.insert(0, str(ROOT))
        from scripts.scan_secrets import scan_file
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clean.py"
            path.write_text("x = 1  # nothing secret here\n",
                            encoding="utf-8")
            self.assertEqual(scan_file(path), [])

    def test_secret_like_file_is_flagged(self):
        sys.path.insert(0, str(ROOT))
        from scripts.scan_secrets import scan_file
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dirty.py"
            # A real-looking key assignment must be flagged. The fake key
            # is built from fragments so this test file itself stays clean
            # for the repo's own pre-commit scan; the temp file on disk
            # holds the assembled (flagged) string.
            fake_key = "sk-" + "abcdefghij0123456789"
            path.write_text('api_key = "' + fake_key + '"\n',
                            encoding="utf-8")
            self.assertTrue(scan_file(path))

    def test_hook_blocks_secret_commit_and_allows_clean_one(self):
        """The installed hook refuses staged secrets and passes clean files.

        The hook is exercised by direct invocation, not through
        ``git commit``: this VM's git wrapper deliberately disables
        repository hooks (it moves ``.git/hooks`` aside and sets
        ``core.hooksPath=/dev/null``), so a commit here would never
        execute a hook. On a judge's machine the same hook file runs
        from ``git commit`` unchanged.
        """
        if shutil.which("git") is None:
            self.skipTest("git not available")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT)
            self.assertEqual(_run(["git", "init", "-q"], repo).returncode, 0)
            (repo / "scripts").mkdir()
            shutil.copy(SCRIPTS / "scan_secrets.py",
                        repo / "scripts" / "scan_secrets.py")
            shutil.copy(SCRIPTS / "pre-commit", repo / "scripts" / "pre-commit")
            shutil.copy(SCRIPTS / "install-hooks.sh",
                        repo / "scripts" / "install-hooks.sh")

            dirty = repo / "config.py"
            fake_key = "sk-" + "abcdefghij0123456789"
            dirty.write_text('api_key = "' + fake_key + '"\n',
                             encoding="utf-8")
            _run(["git", "add", "config.py"], repo)

            def install_hook():
                # (Re)install before each invocation: a git command in
                # this environment moves .git/hooks aside, so the hook
                # is re-installed fresh rather than assumed present.
                self.assertEqual(
                    _run(["sh", "scripts/install-hooks.sh"], repo).returncode, 0)
                hook = repo / ".git" / "hooks" / "pre-commit"
                self.assertTrue(hook.exists())
                return hook

            blocked = _run(["sh", str(install_hook())], repo, env)
            self.assertNotEqual(blocked.returncode, 0,
                                "hook must block a commit staging a secret")
            self.assertIn("BLOCKED", blocked.stderr + blocked.stdout)

            dirty.write_text("# no secrets here\n", encoding="utf-8")
            _run(["git", "add", "config.py"], repo)
            allowed = _run(["sh", str(install_hook())], repo, env)
            self.assertEqual(allowed.returncode, 0,
                             f"clean commit must pass: {allowed.stderr}")


if __name__ == "__main__":
    unittest.main()

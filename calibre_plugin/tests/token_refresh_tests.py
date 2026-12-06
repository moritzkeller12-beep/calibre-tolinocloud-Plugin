"""Tests fuer das Standalone-Skript ``tools/token_refresh.py``.

Das Skript laeuft ausserhalb des Plugins (systemd, Cron); geprueft werden die
Helfer und der Exit-Code, ohne Calibre zu starten.
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools import token_refresh


class RunnerTests(unittest.TestCase):

    def run_runner(self, rotated, failed):
        root = Path(tempfile.mkdtemp(prefix="tolino-runner-"))
        self.addCleanup(shutil.rmtree, root, True)
        package = root / token_refresh.PACKAGE
        module = package / token_refresh.MODULE
        module.mkdir(parents=True)
        (package / "__init__.py").write_text("")
        (module / "__init__.py").write_text("")
        (module / "token_vault.py").write_text(
            "class Vault:\n"
            "    def keepalive_refresh(self, only_due=False):\n"
            "        return %d, %d\n"
            "TOKEN_VAULT = Vault()\n" % (rotated, failed))
        code = token_refresh.RUNNER.format(root=str(root))
        done = subprocess.run([sys.executable, "-c", code],
                              capture_output=True, text=True, check=False)
        self.assertIn("%d Konto/Konten erneuert, %d fehlgeschlagen"
                      % (rotated, failed), done.stdout)
        return done.returncode

    def test_the_exit_code_follows_the_failures(self):
        for rotated, failed, code in ((0, 1, 1), (2, 0, 0)):
            with self.subTest(rotated=rotated, failed=failed):
                self.assertEqual(code, self.run_runner(rotated, failed))

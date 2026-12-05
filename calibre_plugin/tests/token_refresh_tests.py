"""Tests fuer das Standalone-Skript ``tools/token_refresh.py``.

Das Skript laeuft ausserhalb des Plugins (systemd, Cron); geprueft werden die
Helfer und der Exit-Code, ohne Calibre zu starten.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools import token_refresh


class HelperTests(unittest.TestCase):
    """Konfigurationsordner, Plugin-ZIP und Entpacken."""

    def test_an_explicit_directory_wins_over_the_environment(self):
        with patch.dict(os.environ, {"CALIBRE_CONFIG_DIRECTORY": "/tmp/env"}):
            self.assertEqual(Path("/tmp/env"), token_refresh.config_dir())
        self.assertEqual(Path("/tmp/kalibre"),
                         token_refresh.config_dir("/tmp/kalibre"))

    def test_the_installed_plugin_is_found_or_an_explicit_path_wins(self):
        with tempfile.TemporaryDirectory() as directory:
            plugins = Path(directory) / "plugins"
            plugins.mkdir()
            archive = plugins / token_refresh.PLUGIN_ZIP
            archive.write_bytes(b"")
            self.assertEqual(archive,
                             token_refresh.plugin_zip(None, directory))
        self.assertEqual(Path("/tmp/plugin.zip"),
                         token_refresh.plugin_zip("/tmp/plugin.zip", "/tmp"))

    def test_a_missing_plugin_zip_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SystemExit):
                token_refresh.plugin_zip(None, directory)

    def test_the_archive_becomes_an_importable_package(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "plugin.zip"
            with zipfile.ZipFile(archive, "w") as source:
                source.writestr("__init__.py", "")
                source.writestr("token_vault.py", "wert = 1\n")
            root = token_refresh.unpack(archive, Path(directory) / "out")
            package = root / token_refresh.PACKAGE
            module = package / token_refresh.MODULE
            self.assertTrue((package / "__init__.py").is_file())
            self.assertEqual(
                "wert = 1\n",
                (module / "token_vault.py").read_text(encoding="utf-8"))


class RunnerTests(unittest.TestCase):
    """Der Runner im calibre-debug-Prozess meldet den Exit-Code."""

    def run_runner(self, rotated, failed):
        """RUNNER in einem eigenen Prozess ausfuehren; Exit-Code zurueckgeben."""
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

    def test_main_returns_the_runner_exit_code(self):
        def run(command, env, check):
            return types.SimpleNamespace(returncode=1)

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(token_refresh.shutil, "which",
                             return_value="/usr/bin/calibre-debug"), \
                patch.object(token_refresh, "plugin_zip",
                             return_value=Path("/tmp/plugin.zip")), \
                patch.object(token_refresh, "unpack",
                             return_value=Path(directory)), \
                patch.object(token_refresh.subprocess, "run", run):
            self.assertEqual(1, token_refresh.main([]))

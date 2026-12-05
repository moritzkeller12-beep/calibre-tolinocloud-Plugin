"""Tests fuer das Standalone-Skript ``tools/token_refresh.py``.

Das Skript laeuft ausserhalb des Plugins (systemd, Cron); geprueft werden die
Helfer und die Weitergabe des Exit-Codes, ohne Calibre zu starten.
"""
import os
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tools import token_refresh


class ConfigDirTests(unittest.TestCase):
    """Calibres Konfigurationsordner -- wie Calibre selbst ihn bestimmt."""

    def test_an_explicit_directory_wins(self):
        self.assertEqual(Path("/tmp/kalibre"),
                         token_refresh.config_dir("/tmp/kalibre"))

    def test_the_environment_variable_is_used(self):
        with patch.dict(os.environ, {"CALIBRE_CONFIG_DIRECTORY": "/tmp/env"}):
            self.assertEqual(Path("/tmp/env"), token_refresh.config_dir())


class PluginZipTests(unittest.TestCase):
    """Das installierte Plugin-ZIP wird gefunden oder klar abgelehnt."""

    def test_the_installed_plugin_is_found_in_the_config_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            plugins = Path(directory) / "plugins"
            plugins.mkdir()
            archive = plugins / token_refresh.PLUGIN_ZIP
            archive.write_bytes(b"")
            self.assertEqual(archive,
                             token_refresh.plugin_zip(None, directory))

    def test_an_explicit_path_wins(self):
        self.assertEqual(Path("/tmp/plugin.zip"),
                         token_refresh.plugin_zip("/tmp/plugin.zip", "/tmp"))

    def test_a_missing_plugin_zip_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(SystemExit):
                token_refresh.plugin_zip(None, directory)


class UnpackTests(unittest.TestCase):
    """Das ZIP wird als importierbares Paket entpackt."""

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
    """Der Exit-Code des Runners erreicht den Aufrufer."""

    def run_main(self, returncode):
        calls = []

        def run(command, env, check):
            calls.append(command)
            return types.SimpleNamespace(returncode=returncode)

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(token_refresh.shutil, "which",
                             return_value="/usr/bin/calibre-debug"), \
                patch.object(token_refresh, "plugin_zip",
                             return_value=Path("/tmp/plugin.zip")), \
                patch.object(token_refresh, "unpack",
                             return_value=Path(directory)), \
                patch.object(token_refresh.subprocess, "run", run):
            self.assertEqual(returncode, token_refresh.main([]))
        return calls[0][-1]

    def test_a_failed_rotation_is_reported(self):
        code = self.run_main(1)
        self.assertIn("rotated, failed =", code)
        self.assertIn("sys.exit(1 if failed else 0)", code)

    def test_a_successful_rotation_keeps_zero(self):
        code = self.run_main(0)
        self.assertIn("%d Konto/Konten erneuert", code)

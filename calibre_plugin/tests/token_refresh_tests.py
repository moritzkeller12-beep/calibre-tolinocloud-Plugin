"""Tests fuer das Standalone-Skript ``tools/token_refresh.py``.

Das Skript laeuft ausserhalb des Plugins (systemd, Cron); geprueft werden die
Helfer und die Weitergabe des Exit-Codes, ohne Calibre zu starten.
"""
import contextlib
import io
import os
import shutil
import sys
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
    """Der Runner im calibre-debug-Prozess meldet den Exit-Code."""

    def run_runner(self, rotated, failed):
        """RUNNER gegen ein Paket-Doppel ausfuehren; Exit-Code zurueckgeben."""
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
        # Jeder Lauf braucht ein frisches Paket: sonst gewinnt der Cache
        # aus dem vorigen Test.
        saved_modules = {name: value for name, value in sys.modules.items()
                         if name == token_refresh.PACKAGE
                         or name.startswith(token_refresh.PACKAGE + ".")}
        saved_path = list(sys.path)

        def restore():
            for name in [name for name in sys.modules
                         if name == token_refresh.PACKAGE
                         or name.startswith(token_refresh.PACKAGE + ".")]:
                del sys.modules[name]
            sys.modules.update(saved_modules)
            sys.path[:] = saved_path

        self.addCleanup(restore)
        for name in saved_modules:
            del sys.modules[name]
        code = token_refresh.RUNNER.format(root=str(root))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as caught:
                exec(compile(code, "<runner>", "exec"), {})
        self.assertIn("%d Konto/Konten erneuert, %d fehlgeschlagen"
                      % (rotated, failed), output.getvalue())
        return caught.exception.code

    def test_a_failed_rotation_exits_nonzero(self):
        self.assertEqual(1, self.run_runner(0, 1))

    def test_a_successful_round_exits_zero(self):
        self.assertEqual(0, self.run_runner(2, 0))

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

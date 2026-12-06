"""Browser-Erkennung an kontrollierten Systemgrenzen.

Kein Test startet einen Browser: ``shutil.which``, ``subprocess.run``, die
Dateipruefungen und (fuer Windows) ein Registry-Doppel werden ersetzt. Die
Auswahl- und Deduplizierungslogik laeuft echt.
"""
import contextlib
import os
import types
import unittest
from unittest.mock import patch

from ..browser_finder import (_collect_candidates,
                              _windows_browser_paths)

EXTRA = "/opt/google/chrome/chrome"


def run_result(stdout="", returncode=0):
    return types.SimpleNamespace(stdout=stdout, returncode=returncode)


@contextlib.contextmanager
def boundaries(mapping, sandbox=False, files=False, dirs=False, access=False,
               run=None):
    file_check = (patch("os.path.isfile", side_effect=files) if callable(files)
                  else patch("os.path.isfile", return_value=files))
    dir_check = (patch("os.path.isdir", side_effect=dirs) if callable(dirs)
                 else patch("os.path.isdir", return_value=dirs))
    with patch("shutil.which", lambda name: mapping.get(name)), \
            patch("calibre_plugin.browser_finder.in_flatpak_sandbox",
                  return_value=sandbox), \
            file_check, dir_check, \
            patch("os.access", return_value=access), \
            patch("subprocess.run", return_value=run) as run_mock:
        yield run_mock


class LinuxCandidateTests(unittest.TestCase):

    def test_path_and_extra_paths_are_merged_without_duplicates(self):
        mapping = {"chrome": EXTRA, "chromium": "/usr/bin/chromium"}
        with boundaries(mapping, files=lambda path: path == EXTRA,
                        access=True):
            found, status = _collect_candidates(home="/home/test")
        self.assertEqual("", status)
        self.assertEqual([[EXTRA], ["/usr/bin/chromium"]], found)


class FlatpakTests(unittest.TestCase):

    def test_host_launchers_are_composed_only_inside_the_sandbox(self):
        output = "NATIVE /usr/bin/chromium\nFLATPAK com.brave.Browser\n"
        with boundaries({"flatpak-spawn": "/usr/bin/flatpak-spawn"},
                        sandbox=True, run=run_result(output)) as run:
            found, status = _collect_candidates(home="/home/test")
        self.assertEqual("ok", status)
        self.assertIn(["/usr/bin/flatpak-spawn", "--host", "/usr/bin/chromium"],
                      found)
        self.assertIn(["/usr/bin/flatpak-spawn", "--host", "flatpak", "run",
                       "--command=brave", "com.brave.Browser"], found)
        # Der Host-Aufruf fragt die erlaubten Launcher ab, nie ein Profil.
        script = run.call_args[0][0][-1]
        self.assertIn("org.chromium.Chromium", script)
        self.assertNotIn("--user-data-dir", script)


class FakeWinreg:

    HKEY_CURRENT_USER = 1
    HKEY_LOCAL_MACHINE = 2
    KEY_READ = 0x20019
    KEY_WOW64_64KEY = 0x100
    KEY_WOW64_32KEY = 0x200

    def __init__(self, entries):
        self.entries = entries
        self.opened = []

    def OpenKey(self, root, path, _reserved, access):
        executable = path.rsplit("\\", 1)[-1]
        view = access & (self.KEY_WOW64_64KEY | self.KEY_WOW64_32KEY)
        key = (root, view, executable)
        if key not in self.entries:
            raise OSError(2, "not found")
        self.opened.append(key)
        return key

    def QueryValueEx(self, key, _name):
        value = self.entries[key]
        if value is None:
            raise OSError(2, "no default value")
        return value, 1

    def CloseKey(self, _key):
        return None


class WindowsTests(unittest.TestCase):

    CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

    def registry(self):
        hkcu, hklm = FakeWinreg.HKEY_CURRENT_USER, FakeWinreg.HKEY_LOCAL_MACHINE
        view64 = FakeWinreg.KEY_WOW64_64KEY
        view32 = FakeWinreg.KEY_WOW64_32KEY
        return FakeWinreg({
            # Dieselbe Installation in beiden Views: nur einmal melden.
            (hkcu, view64, "chrome.exe"): '"%s"' % self.CHROME,
            (hkcu, view32, "chrome.exe"): '"%s"' % self.CHROME,
            (hklm, 0, "msedge.exe"): self.EDGE,
            # Eintrag ohne Standardwert: ueberspringen, nicht abstuerzen.
            (hklm, view32, "brave.exe"): None,
            # Registriert, aber nicht mehr vorhanden: nicht melden.
            (hkcu, 0, "opera.exe"): r"C:\Gone\opera.exe",
        })

    def test_registered_browsers_are_deduplicated_and_checked(self):
        def exists(path):
            return os.path.normcase(path) in (os.path.normcase(self.CHROME),
                                              os.path.normcase(self.EDGE))

        with patch("os.path.isfile", side_effect=exists):
            found = _windows_browser_paths(self.registry())
        self.assertEqual([[self.CHROME], [self.EDGE]], found)

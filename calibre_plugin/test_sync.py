"""Einstieg der Testsuite: laedt alle thematischen Module.

Der dokumentierte Aufruf bleibt ``python3 -m unittest calibre_plugin.test_sync``.
``python3 -m unittest discover -s calibre_plugin/tests -t .`` laedt dieselben
Dateien; die Qt-/Chromium-Stubs richten die Testmodule selbst in
``setUpModule`` ein.
"""
import os
import unittest

_TESTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests")
# Gitignorierte Live-Tests sprechen echte Konten an und laufen nie mit.
_LIVE_FILES = frozenset(("live_tests.py", "live_checks.py"))


def load_tests(loader, _tests, _pattern):
    """Alle ``*_tests.py`` im Testpaket laden -- ohne lokale Live-Tests."""
    suite = unittest.TestSuite()
    for filename in sorted(os.listdir(_TESTS)):
        if not filename.endswith("_tests.py") or filename in _LIVE_FILES:
            continue
        suite.addTests(loader.loadTestsFromName(
            "%s.tests.%s" % (__package__, filename[:-3])))
    return suite

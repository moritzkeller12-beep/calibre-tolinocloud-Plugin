"""Einstieg der Testsuite: laedt alle thematischen Module.

Der dokumentierte Aufruf bleibt ``python3 -m unittest calibre_plugin.test_sync``.
``python3 -m unittest discover -s calibre_plugin/tests -t .`` laedt dieselben
Dateien; die Qt-/Chromium-Stubs richten die Testmodule selbst in
``setUpModule`` ein.
"""
import os
import unittest

_TESTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tests")


def load_tests(loader, _tests, _pattern):
    """Alle ``*_tests.py`` im Testpaket laden -- ohne lokale Live-Tests.

    ``live_tests.py`` ist gitignoriert, spricht echte Konten an und wuerde
    Einmal-Tokens rotieren; der normale Lauf laesst ihn aus.
    """
    suite = unittest.TestSuite()
    for filename in sorted(os.listdir(_TESTS)):
        if not filename.endswith("_tests.py") or filename == "live_tests.py":
            continue
        suite.addTests(loader.loadTestsFromName(
            "%s.tests.%s" % (__package__, filename[:-3])))
    return suite

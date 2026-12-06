"""Einstieg der Testsuite: laedt alle thematischen Module.

Der dokumentierte Aufruf bleibt ``python3 -m unittest calibre_plugin.test_sync``.
``python3 -m unittest discover -s calibre_plugin/tests -t .`` laedt dieselben
Dateien; die Qt-/Chromium-Stubs richten die Testmodule selbst in
``setUpModule`` ein.
"""
import os
import unittest


def load_tests(loader, _tests, _pattern):
    """Alle ``*_tests.py`` im Testpaket laden -- ohne lokale Live-Tests.

    ``live_tests.py`` ist gitignoriert, spricht echte Konten an und wuerde
    Einmal-Tokens rotieren; der normale Lauf laesst ihn aus.
    """
    return unittest.TestSuite(
        loader.loadTestsFromName('%s.tests.%s' % (__package__, filename[:-3]))
        for filename in sorted(os.listdir(os.path.join(os.path.dirname(__file__), "tests")))
        if filename.endswith("_tests.py") and filename != "live_tests.py")

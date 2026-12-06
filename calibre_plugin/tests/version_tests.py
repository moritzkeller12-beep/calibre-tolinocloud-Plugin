"""Update-Prüfung gegen den Stand auf GitHub main.

Kein echtes Netz: der Opener ist ein Doppel und liefert festen Quelltext.
"""
import unittest

from .. import version


class Response:

    def __init__(self, text):
        self.text = text

    def read(self):
        return self.text.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def opener(text):
    def open_(request, timeout):
        open_.request, open_.timeout = request, timeout
        return Response(text)
    return open_


def source(number):
    return "# Kopf\nPLUGIN_VERSION = (%d, %d, %d)\n" % number


class VersionCheckTests(unittest.TestCase):

    def test_the_version_is_read_from_main(self):
        current = version.PLUGIN_VERSION
        newer = (current[0], current[1], current[2] + 1)
        open_ = opener(source(newer))
        self.assertEqual(newer, version.version_on_main(open_, timeout=3))
        self.assertEqual(3, open_.timeout)
        self.assertTrue(open_.request.full_url.endswith(
            "calibre_plugin/version.py"))
        # Fuehrende Nullen wie in README/CHANGELOG bleiben erhalten.
        self.assertEqual("0.1.09", version.version_text((0, 1, 9)))

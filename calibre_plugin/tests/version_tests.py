"""Update-Prüfung gegen den Stand auf GitHub main.

Kein echtes Netz: der Opener ist ein Doppel und liefert festen Quelltext.
"""
import unittest
from urllib.error import HTTPError

from .. import version


class Response:
    """Minimale Antwort: nur der gelesene Text zaehlt."""

    def __init__(self, text):
        self.text = text

    def read(self):
        return self.text.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def opener(text):
    """Opener-Doppel: merkt sich Request und Frist, liefert festen Text."""
    def open_(request, timeout):
        open_.request, open_.timeout = request, timeout
        return Response(text)
    return open_


def source(number):
    return "# Kopf\nPLUGIN_VERSION = (%d, %d, %d)\n" % number


class VersionCheckTests(unittest.TestCase):
    """Nur die Version auf main zaehlt -- numerisch, nicht als Text."""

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

    def test_an_older_main_without_version_file_uses_init(self):
        """Vor dem Umzug der Version liegt sie noch in __init__.py."""
        older = (0, 1, 9)
        urls = []

        def open_(request, timeout):
            urls.append(request.full_url)
            if request.full_url.endswith("version.py"):
                raise HTTPError(request.full_url, 404, "Not Found", None, None)
            return Response(source(older))

        self.assertEqual(older, version.version_on_main(open_))
        self.assertEqual([version.MAIN_URL, version.FALLBACK_URL], urls)

    def test_text_without_a_version_is_an_error(self):
        self.assertRaises(ValueError, version.version_on_main,
                          opener("<html>keine Version</html>"))

    def test_a_non_404_error_is_reraised_and_its_response_closed(self):
        class Body:
            closed = False

            def close(self):
                self.closed = True

        body = Body()

        def open_(request, timeout):
            raise HTTPError(request.full_url, 500, "Server", None, body)

        with self.assertRaises(HTTPError):
            version.version_on_main(open_)
        self.assertTrue(body.closed)

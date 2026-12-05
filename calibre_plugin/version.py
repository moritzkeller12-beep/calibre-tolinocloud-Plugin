"""Plugin-Version und Abgleich mit dem Stand auf GitHub main."""
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PLUGIN_VERSION = (0, 1, 10)

BASE_URL = ("https://raw.githubusercontent.com/moritzkeller12-beep/"
            "calibre-tolinocloud-Plugin/main/")
# Die Version steht in dieser Datei; ein main-Stand vor dem Umzug trägt
# sie noch in __init__.py.
MAIN_URL = BASE_URL + "calibre_plugin/version.py"
FALLBACK_URL = BASE_URL + "__init__.py"
_VERSION = re.compile(r"^PLUGIN_VERSION\s*=\s*\(\s*(\d+),\s*(\d+),\s*(\d+)\s*\)",
                      re.M)
TIMEOUT = 10


def version_text(version=PLUGIN_VERSION):
    """Version als «0.1.09» -- dieselbe Schreibweise wie README/CHANGELOG."""
    return "%d.%d.%02d" % tuple(version)


def _read(url, opener, timeout):
    """Quelltext einer Datei auf main lesen; der Opener ist die Testnaht."""
    request = Request(url, headers={"User-Agent": "calibre-tolino-cloud-sync"})
    with opener(request, timeout=timeout) as response:
        return response.read().decode("utf-8", "replace")


def version_on_main(opener=urlopen, timeout=TIMEOUT):
    """Die Version im Quelltext auf main lesen; Fehler werden weitergegeben."""
    try:
        text = _read(MAIN_URL, opener, timeout)
    except HTTPError as exc:
        try:
            if exc.code != 404:
                raise
        finally:
            # Die Fehlerantwort haelt sonst ihren Socket bis zum GC offen.
            exc.close()
        text = _read(FALLBACK_URL, opener, timeout)
    match = _VERSION.search(text or "")
    if match is None:
        raise ValueError("keine PLUGIN_VERSION im Quelltext")
    return tuple(int(part) for part in match.groups())

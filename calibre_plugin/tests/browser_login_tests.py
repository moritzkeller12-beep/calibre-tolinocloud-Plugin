"""Fallbacks der Browser-Anmeldung: Token-Auswahl und Abbruchmeldungen.

Geprueft wird die Entscheidungslogik ohne Browserfenster: welche gelesenen
Tokens brauchbar sind, was ohne PyCryptodome passiert und welche Meldung der
Nutzer je Fensterzustand bekommt.
"""
import base64
import json
import time
import unittest
from unittest.mock import patch

from ..browser_login import (_exchange_grabbed_token, _exchange_live_grab,
                             grab_live_refresh)
from ..errors import TolinoAuthError, TolinoError

# Ein formal gueltiger CryptoJS-Blob ("Salted__" + Salt + ein Block),
# damit der Decoder wirklich nach PyCryptodome fragt.
BLOB = base64.b64encode(b"Salted__" + b"12345678" + b"\x00" * 16).decode()


THALIA = "https://www.thalia.de"


def jwt(iat=None, typ="Refresh", iss=THALIA):
    payload = {"iat": int(time.time() if iat is None else iat), "typ": typ}
    if iss:
        payload["iss"] = iss
    head = base64.urlsafe_b64encode(b'{"alg":"HS512","typ":"JWT"}')
    body = base64.urlsafe_b64encode(json.dumps(payload).encode())
    return "%s.%s.sig" % (head.decode().rstrip("="), body.decode().rstrip("="))


class FakeTolinoClient:

    instances = []
    failure = None

    def __init__(self, partner_id, hardware, **_kwargs):
        self.partner_id = partner_id
        self.hardware = hardware
        self.refresh = ""
        self.refresh_in = ""
        self.access = "access"
        self.expires_at = 123.0
        FakeTolinoClient.instances.append(self)

    def _login(self):
        if FakeTolinoClient.failure is not None:
            raise FakeTolinoClient.failure
        self.refresh_in = self.refresh


class FakeClientCase(unittest.TestCase):

    def setUp(self):
        FakeTolinoClient.instances = []
        FakeTolinoClient.failure = None
        patcher = patch("calibre_plugin.browser_login.TolinoClient",
                        FakeTolinoClient)
        patcher.start()
        self.addCleanup(patcher.stop)


class ExchangeTests(FakeClientCase):

    def test_the_freshest_refresh_token_of_a_known_shop_is_used(self):
        access = jwt(iat=2000, typ="Access")
        older = jwt(iat=1000)
        newer = jwt(iat=1500)
        result = _exchange_grabbed_token("hw", {"hardware": []},
                                        [access, older, newer])
        self.assertEqual((newer, "hw", 1), result[:3])
        # Der Access-Token aus genau diesem Tausch wird mitgespeichert: der
        # naechste Zugriff darf nicht sofort ein zweites Mal rotieren.
        self.assertEqual(("access", 123.0), result[3:])
        self.assertEqual(newer, FakeTolinoClient.instances[0].refresh_in)


class GrabFlowTests(FakeClientCase):

    def test_a_successful_grab_returns_token_partner_and_closes(self):
        with patch("calibre_plugin.cdp.launch_reader_window"), \
                patch("calibre_plugin.cdp.grab_once_from_grabber",
                      return_value={"refresh": [jwt()], "hardware": []}), \
                patch("calibre_plugin.cdp.grabber_window_state",
                      return_value={"window": True, "reader_tab": True}), \
                patch("calibre_plugin.cdp.close_grabber_window",
                      return_value=True) as close:
            refresh, hardware, partner, access, expires = grab_live_refresh(
                "hw", timeout=5)
        self.assertTrue(refresh.startswith("eyJ"))
        self.assertEqual(("hw", 1), (hardware, partner))
        self.assertEqual(("access", 123.0), (access, expires))
        self.assertTrue(close.called)


    def test_a_storage_error_is_not_a_rejected_grant(self):
        FakeTolinoClient.failure = TolinoError("Speichern fehlgeschlagen")
        rejected = set()
        with self.assertRaises(TolinoError):
            _exchange_live_grab(
                "hw", {"refresh": [jwt()], "hardware": []}, rejected)
        self.assertEqual(set(), rejected)


    def test_a_closed_window_after_a_rejected_token_is_closed_and_reported(self):
        FakeTolinoClient.failure = TolinoAuthError("invalid_grant", code="A01")
        # Einmal gelesen, dann ist das Fenster weg: der Grab liefert nichts
        # mehr, und die drei verpassten Endpunkt-Checks brechen ab.
        grabs = [{"refresh": [jwt()], "hardware": []}] + [None] * 3
        with patch("calibre_plugin.cdp.launch_reader_window"), \
                patch("calibre_plugin.cdp.grab_once_from_grabber",
                      side_effect=grabs), \
                patch("calibre_plugin.cdp.grabber_window_state",
                      return_value={"window": False}), \
                patch("calibre_plugin.cdp.close_grabber_window",
                      return_value=True) as close, \
                patch("calibre_plugin.browser_login._NEW_TOKEN_INTERVAL", 0), \
                patch("calibre_plugin.browser_login._WINDOW_CHECK_INTERVAL", 0):
            with self.assertRaises(TolinoAuthError) as caught:
                grab_live_refresh("hw", timeout=5)
        self.assertEqual("B02", caught.exception.code)
        self.assertIn("kein gültiger Zugang", str(caught.exception))
        self.assertTrue(close.called)

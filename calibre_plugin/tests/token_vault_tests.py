"""Der gemeinsame Token-Vault: Rotation, Persistenz, Keep-alive, Relogin.

Der Vault spricht einen Loopback-Token-Endpunkt an (echte Sockets) und
schreibt in einen echten Einstellungsspeicher; geprüft wird, was nach einem
Tausch im Konto steht und was bei Ablehnung oder belegtem Lock passiert.
"""
import base64
import contextlib
import json
import time
from urllib.parse import parse_qs

from .. import config
from ..errors import TolinoAuthError
from ..token_vault import (REFRESH_MARGIN_FRACTION, REFRESH_MARGIN_MIN,
                           TOKEN_VAULT, check_stored_login, refresh_schedule,
                           start_token_keepalive, stop_token_keepalive)
from ._support import (JSON_HEADERS, LocalHTTP, PreferencesCase,
                       break_settings, local_tolino_endpoints)


def refresh_jwt(iat, lifetime):
    payload = base64.urlsafe_b64encode(json.dumps(
        {"iat": iat, "exp": iat + lifetime}).encode()).decode().rstrip("=")
    return "h.%s.s" % payload


class TokenServer:

    def __init__(self, rejected=(), fail_status=None, broken=False,
                 during=None):
        self.rejected = set(rejected)
        self.fail_status = fail_status
        self.broken = broken
        self.during = during
        self.count = 0
        self.server = LocalHTTP(self.respond)

    def respond(self, method, path, headers, payload):
        form = parse_qs((payload or b"").decode("utf-8"))
        if self.during is not None:
            self.during()
        if self.fail_status:
            return self.fail_status, JSON_HEADERS, b'{"error": "server"}'
        if self.broken:
            return (200, JSON_HEADERS,
                    json.dumps({"refresh_token": "rot"}).encode())
        token = (form.get("refresh_token") or [""])[0]
        if token in self.rejected:
            body = json.dumps({"error": "invalid_grant"}).encode()
            return 400, JSON_HEADERS, body
        self.count += 1
        body = json.dumps({"access_token": "acc-%d" % self.count,
                           "refresh_token": "rot-%d" % self.count,
                           "expires_in": 3600}).encode()
        return 200, JSON_HEADERS, body

    @property
    def used_tokens(self):
        return [(parse_qs(request["body"].decode("utf-8"))
                 .get("refresh_token") or [""])[0]
                for request in self.server.requests]


class VaultCase(PreferencesCase):

    @contextlib.contextmanager
    def vault(self, server):
        with server.server as running, local_tolino_endpoints(running.origin):
            yield running


class LoginTests(VaultCase):

    def test_a_login_rotates_the_token_and_stores_the_hardware_id(self):
        server = TokenServer()
        config.save_account("A", {"refresh_token": "start"})
        with self.vault(server):
            client = TOKEN_VAULT.login("A")
        self.assertEqual("rot-1", client.refresh)
        self.assertEqual("rot-1", config.account_summary("A")["refresh_token"])
        self.assertEqual(["start"], server.used_tokens)
        self.assertEqual("A", client.account_name)
        stored = config.account_summary("A")["hardware_id"]
        self.assertTrue(stored)
        self.assertEqual(client.hardware, stored)


    def test_a_rejected_token_is_cleared(self):
        server = TokenServer(rejected={"verloren"})
        config.save_account("A", {"refresh_token": "verloren"})
        with self.vault(server):
            with self.assertRaises(TolinoAuthError) as caught:
                TOKEN_VAULT.login("A")
        self.assertEqual("A01", caught.exception.code)
        self.assertEqual("", config.account_summary("A")["refresh_token"])


    def test_a_stored_access_token_spares_the_exchange_without_writes(self):
        server = TokenServer()
        config.save_account("A", {"refresh_token": "start", "hardware_id": "hw",
                                  "access_token": "acc-gut",
                                  "access_expires_at": time.time() + 1800})
        break_settings(self)
        with self.vault(server):
            client = TOKEN_VAULT.login("A")
        self.assertEqual("acc-gut", client.access)
        self.assertEqual([], server.server.requests)


class LockTests(VaultCase):

    def test_a_revoked_access_token_needs_a_server_probe(self):
        """Ein lokal noch gueltiger Access-Token beweist keinen Zugang.

        Ohne Serverkontakt meldete «Anmeldung pruefen» «Angemeldet.» fuer
        einen laengst widerrufenen Token.
        """
        from unittest.mock import patch

        class Dead:
            def probe_session(self):
                raise TolinoAuthError("abgelehnt", code="A01")

        config.save_account("A", {"refresh_token": "tok", "hardware_id": "hw"})
        with patch.object(TOKEN_VAULT, "login", return_value=Dead()):
            status, _message = check_stored_login("A")
        self.assertEqual("invalid", status)

    def test_malformed_and_concurrent_rotations_are_errors_not_rejections(self):
        server = TokenServer(broken=True)
        config.save_account("A", {"refresh_token": "start",
                                  "hardware_id": "hw"})
        with self.vault(server):
            status, message = check_stored_login("A")
        self.assertEqual("error", status)
        self.assertIn("Anmelde-Antwort", message)
        self.assertEqual("start",
                         config.account_summary("A")["refresh_token"])

        def rotate_during_exchange():
            config.save_refresh_token("A", "concurrent", "start")

        server = TokenServer(during=rotate_during_exchange)
        with self.vault(server):
            status, message = check_stored_login("A")
        self.assertEqual("error", status)
        self.assertIn("gespeichert", message)
        self.assertEqual("concurrent",
                         config.account_summary("A")["refresh_token"])


class KeepaliveTests(VaultCase):

    def test_access_expiry_alone_does_not_make_a_refresh_due(self):
        server = TokenServer()
        config.save_account("A", {"refresh_token": "opaque", "hardware_id": "hw",
                                  "access_token": "acc",
                                  "access_expires_at": time.time() - 60})
        self.assertIsNone(TOKEN_VAULT.due_in("A"))
        with self.vault(server):
            self.assertEqual((0, 0),
                             TOKEN_VAULT.keepalive_refresh(only_due=True))
        self.assertEqual([], server.server.requests)
        self.assertEqual("opaque", config.account_summary("A")["refresh_token"])

    def test_only_the_refresh_token_lifetime_sets_the_due_time(self):
        now = time.time()
        lifetime, age = 3600, 100
        refresh = refresh_jwt(int(now) - age, lifetime)
        config.save_account("A", {"refresh_token": "start"})
        config.save_credentials("A", refresh, "hw",
                                access_token="acc", access_expires_at=now - 60)
        margin = max(REFRESH_MARGIN_MIN, lifetime * REFRESH_MARGIN_FRACTION)
        self.assertAlmostEqual(lifetime - age - margin,
                               TOKEN_VAULT.due_in("A"), delta=5)

    def test_refresh_schedule_reports_expiry_and_planned_renewal(self):
        now = time.time()
        lifetime, age = 3600, 100
        refresh = refresh_jwt(int(now) - age, lifetime)
        config.save_account("A", {"refresh_token": "start"})
        config.save_credentials("A", refresh, "hw",
                                access_token="acc", access_expires_at=now - 60)
        margin = max(REFRESH_MARGIN_MIN, lifetime * REFRESH_MARGIN_FRACTION)
        expires_at, renew_at, due = refresh_schedule("A", now=now)
        self.assertEqual(int(now) - age + lifetime, expires_at)
        self.assertEqual(int(now) - age + lifetime - margin, renew_at)
        self.assertAlmostEqual(renew_at - now, due, delta=1)

    def test_refresh_schedule_marks_unknown_lifetime(self):
        config.save_account("A", {"refresh_token": "opaque"})
        self.assertEqual((None, None, None), refresh_schedule("A"))

    def test_a_due_refresh_token_is_rotated(self):
        now = time.time()
        lifetime = 3600
        refresh = refresh_jwt(int(now) - 3000, lifetime)
        config.save_account("A", {"refresh_token": "start"})
        config.save_credentials("A", refresh, "hw", access_expires_at=now + 3600)
        server = TokenServer()
        with self.vault(server):
            self.assertEqual((1, 0),
                             TOKEN_VAULT.keepalive_refresh(only_due=True))
        self.assertEqual([refresh], server.used_tokens)
        self.assertEqual("rot-1", config.account_summary("A")["refresh_token"])

    def test_one_failing_account_does_not_stop_the_others(self):
        server = TokenServer(rejected={"tok-A"})
        config.save_account("A", {"refresh_token": "tok-A"})
        config.save_account("B", {"refresh_token": "tok-B"})
        with self.vault(server):
            self.assertEqual((1, 1), TOKEN_VAULT.keepalive_refresh())
        self.assertEqual("", config.account_summary("A")["refresh_token"])
        self.assertEqual("rot-1", config.account_summary("B")["refresh_token"])


    def test_the_thread_starts_once_and_stops_cleanly(self):
        self.addCleanup(stop_token_keepalive)
        thread = start_token_keepalive(interval=3600)
        try:
            self.assertIsNotNone(thread)
            self.assertTrue(thread.is_alive())
            self.assertIsNone(start_token_keepalive(interval=3600))
            self.assertTrue(stop_token_keepalive())
            self.assertFalse(thread.is_alive())
            self.assertIsNotNone(start_token_keepalive(interval=3600))
        finally:
            stop_token_keepalive()
        self.assertTrue(stop_token_keepalive())

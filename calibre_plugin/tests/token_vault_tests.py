"""Der gemeinsame Token-Vault: Rotation, Persistenz, Keep-alive, Relogin.

Der Vault spricht einen Loopback-Token-Endpunkt an (echte Sockets) und
schreibt in einen echten Einstellungsspeicher; geprüft wird, was nach einem
Tausch im Konto steht und was bei Ablehnung oder belegtem Lock passiert.
"""
import contextlib
import json
import threading
import time
from urllib.parse import parse_qs

from .. import config
from ..errors import TolinoAuthError
from ..token_vault import (TOKEN_VAULT, check_stored_login,
                           start_token_keepalive, stop_token_keepalive)
from ._support import (JSON_HEADERS, LocalHTTP, PreferencesCase,
                       break_settings, local_tolino_endpoints)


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


    def start_blocking_exchange(self):
        inside, release = threading.Event(), threading.Event()
        results = {}

        class BlockingServer(TokenServer):
            def respond(inner, method, path, headers, payload):
                inside.set()
                release.wait(5)
                return super().respond(method, path, headers, payload)

        def login():
            try:
                results["client"] = TOKEN_VAULT.login("A")
                results["login"] = results["client"].refresh
            except Exception as exc:
                results["error"] = exc

        config.save_account("A", {"refresh_token": "start",
                                  "hardware_id": "hw"})
        thread = threading.Thread(target=login, daemon=True)
        return BlockingServer(), thread, inside, release, results


class LockTests(VaultCase):

    def test_a_malformed_token_response_is_error_not_rejected(self):
        server = TokenServer(broken=True)
        config.save_account("A", {"refresh_token": "start",
                                  "hardware_id": "hw"})
        with self.vault(server):
            status, message = check_stored_login("A")
        self.assertEqual("error", status)
        self.assertIn("Anmelde-Antwort", message)
        self.assertEqual("start",
                         config.account_summary("A")["refresh_token"])

    def test_a_concurrent_rotation_is_error_not_rejected(self):
        def rotate_during_exchange():
            config.save_refresh_token("A", "concurrent", "start")

        server = TokenServer(during=rotate_during_exchange)
        config.save_account("A", {"refresh_token": "start",
                                  "hardware_id": "hw"})
        with self.vault(server):
            status, message = check_stored_login("A")
        self.assertEqual("error", status)
        self.assertIn("gespeichert", message)
        self.assertEqual("concurrent",
                         config.account_summary("A")["refresh_token"])


class KeepaliveTests(VaultCase):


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

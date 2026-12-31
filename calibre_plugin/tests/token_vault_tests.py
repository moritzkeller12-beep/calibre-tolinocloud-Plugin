"""Der gemeinsame Token-Vault: Rotation, Persistenz, Keep-alive, Relogin.

Der Vault spricht einen Loopback-Token-Endpunkt an (echte Sockets) und
schreibt in einen echten Einstellungsspeicher; geprüft wird, was nach einem
Tausch im Konto steht und was bei Ablehnung oder belegtem Lock passiert.
"""
import contextlib
import json
import time
from urllib.parse import parse_qs

from .. import config
from ..errors import TolinoAuthError
from ..token_vault import (REFRESH_MARGIN_FRACTION, REFRESH_MARGIN_MIN,
                           TOKEN_VAULT, check_stored_login, refresh_token_state,
                           start_token_keepalive, stop_token_keepalive)
from ._support import (JSON_HEADERS, LocalHTTP, PreferencesCase,
                       break_settings, local_tolino_endpoints, refresh_jwt)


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
        config.save_manual_credentials(
            "A", refresh, "hw", access_token="acc",
            access_expires_at=now - 60)
        margin = max(REFRESH_MARGIN_MIN, lifetime * REFRESH_MARGIN_FRACTION)
        self.assertAlmostEqual(lifetime - age - margin,
                               TOKEN_VAULT.due_in("A"), delta=5)

    def test_refresh_token_state_reports_expiry_and_planned_renewal(self):
        now = time.time()
        lifetime, age = 3600, 100
        refresh = refresh_jwt(int(now) - age, lifetime)
        config.save_account("A", {"refresh_token": "start"})
        config.save_manual_credentials(
            "A", refresh, "hw", access_token="acc",
            access_expires_at=now - 60)
        margin = max(REFRESH_MARGIN_MIN, lifetime * REFRESH_MARGIN_FRACTION)
        state = refresh_token_state("A", now=now)
        self.assertTrue(state.has_token)
        self.assertEqual(int(now) - age + lifetime, state.expires_at)
        self.assertEqual(int(now) - age + lifetime - margin, state.renew_at)
        self.assertAlmostEqual(state.renew_at - now, state.due_in, delta=1)
        self.assertFalse(state.expired)

    def test_refresh_token_state_uses_issued_at_for_legacy_accounts(self):
        now = time.time()
        lifetime, age = 3600, 100
        refresh = refresh_jwt(int(now) - age, lifetime)
        config.save_account("A", {"refresh_token": refresh})
        self.assertEqual(0, config.account_tokens("A")["refresh_rotated_at"])
        margin = max(REFRESH_MARGIN_MIN, lifetime * REFRESH_MARGIN_FRACTION)
        state = refresh_token_state("A", now=now)
        self.assertEqual(int(now) - age + lifetime, state.expires_at)
        self.assertEqual(int(now) - age + lifetime - margin, state.renew_at)
        self.assertAlmostEqual(state.renew_at - now, state.due_in, delta=1)

    def test_refresh_token_state_marks_unknown_lifetime_and_expiry(self):
        config.save_account("A", {"refresh_token": "opaque"})
        state = refresh_token_state("A")
        self.assertTrue(state.has_token)
        self.assertIsNone(state.expires_at)
        self.assertIsNone(state.renew_at)
        self.assertIsNone(state.due_in)
        self.assertFalse(state.expired)
        self.assertFalse(refresh_token_state("").has_token)
        now = time.time()
        config.save_manual_credentials("A",
                                       refresh_jwt(int(now) - 100, 3600), "hw")
        fresh = refresh_token_state("A", now=now)
        self.assertFalse(fresh.expired)
        self.assertTrue(refresh_token_state(
            "A", now=fresh.expires_at + 1).expired)

    def test_refresh_token_state_keeps_local_clock_skew_in_one_basis(self):
        now = time.time()
        lifetime = 30 * 86400
        # Der Token ist laut lokaler Uhr eine Stunde alt; die Uhr geht also
        # eine Stunde falsch. Frisch gespeichert, daher zaehlt der lokale
        # Empfangszeitpunkt als sichere Basis.
        refresh = refresh_jwt(int(now) - 3600, lifetime)
        config.save_account("A", {"refresh_token": "start"})
        config.save_login_credentials("A", refresh, "hw")
        state = refresh_token_state("A", now=now)
        margin = max(REFRESH_MARGIN_MIN, lifetime * REFRESH_MARGIN_FRACTION)
        self.assertTrue(state.has_token)
        self.assertFalse(state.expired)
        self.assertAlmostEqual(now + lifetime, state.expires_at, delta=5)
        self.assertAlmostEqual(now + lifetime - margin, state.renew_at,
                               delta=5)

    def test_manually_saved_older_token_keeps_its_age(self):
        now = time.time()
        lifetime, age = 30 * 86400, 600
        refresh = refresh_jwt(int(now) - age, lifetime)
        config.save_account("A", {"refresh_token": "start"})
        config.save_manual_credentials("A", refresh, "hw")
        state = refresh_token_state("A", now=now)
        margin = max(REFRESH_MARGIN_MIN, lifetime * REFRESH_MARGIN_FRACTION)
        self.assertEqual(int(now) - age + lifetime, state.expires_at)
        self.assertEqual(int(now) - age + lifetime - margin, state.renew_at)
        self.assertFalse(state.expired)

    def test_saved_expired_token_is_expired_immediately(self):
        now = time.time()
        expired = refresh_jwt(int(now) - 7200, 3600)
        config.save_account("A", {"refresh_token": "start"})
        config.save_manual_credentials("A", expired, "hw")
        state = refresh_token_state("A", now=now)
        self.assertTrue(state.expired)
        self.assertEqual(int(now) - 7200 + 3600, state.expires_at)

    def test_unanchored_legacy_expired_claim_is_not_hard_locked(self):
        now = time.time()
        token = refresh_jwt(int(now) - 7200, 3600)
        config.save_account("A", {"refresh_token": token})
        state = refresh_token_state("A", now=now)
        self.assertTrue(state.has_token)
        self.assertTrue(state.needs_check)
        self.assertFalse(state.expired)
        self.assertIsNone(state.expires_at)
        self.assertIsNone(state.renew_at)
        self.assertTrue(config.mark_refresh_checked("A"))
        checked = refresh_token_state("A", now=now)
        self.assertFalse(checked.needs_check)
        self.assertFalse(checked.expired)

    def test_replacing_token_via_save_account_resets_old_anchor(self):
        now = time.time()
        config.save_account("A", {"refresh_token": "start"})
        config.save_login_credentials(
            "A", refresh_jwt(int(now), 3600), "hw")
        self.assertEqual("local",
                         config.account_tokens("A")["refresh_anchor_basis"])
        old = refresh_jwt(int(now) - 7200, 3600)
        config.save_account("A", {"refresh_token": old})
        state = refresh_token_state("A", now=now)
        self.assertTrue(state.needs_check)
        self.assertFalse(state.expired)
        self.assertIsNone(state.expires_at)

    def test_old_local_fallback_stamp_keeps_expired_token_expired(self):
        now = time.time()
        lifetime = 3600
        token = refresh_jwt(int(now) - 7200, lifetime)
        # Altversion speicherte bei abgelaufenem Token die lokale Fallback-Zeit
        # und zeigte rohes exp; das muss nach dem Update abgelaufen bleiben.
        config.save_account("A", {"refresh_token": token,
                                  "refresh_rotated_at": int(now)})
        state = refresh_token_state("A", now=now)
        self.assertTrue(state.expired)
        self.assertEqual(0.0, state.due_in)
        self.assertEqual(int(now) - 7200 + lifetime, state.expires_at)

    def test_exp_only_token_has_expiry_but_no_plan(self):
        import base64
        now = time.time()
        segment = base64.urlsafe_b64encode(json.dumps(
            {"exp": int(now) + 3600}).encode()).decode().rstrip("=")
        token = "h.%s.s" % segment
        config.save_account("A", {"refresh_token": token})
        state = refresh_token_state("A", now=now)
        self.assertTrue(state.has_token)
        self.assertEqual(int(now) + 3600, state.expires_at)
        self.assertIsNone(state.renew_at)
        self.assertIsNone(state.due_in)
        self.assertFalse(state.expired)
        later = refresh_token_state("A", now=now + 3700)
        self.assertFalse(later.expired)
        self.assertIsNone(later.expires_at)
        config.save_login_credentials("A", token, "hw")
        fresh = refresh_token_state("A", now=now)
        self.assertEqual(int(now) + 3600, fresh.expires_at)
        self.assertIsNone(fresh.renew_at)
        self.assertFalse(fresh.expired)
        self.assertTrue(refresh_token_state("A", now=now + 3700).expired)

    def test_fresh_exp_only_with_clock_skew_is_not_falsely_expired(self):
        import base64
        now = time.time()
        segment = base64.urlsafe_b64encode(json.dumps(
            {"exp": int(now) - 3600}).encode()).decode().rstrip("=")
        token = "h.%s.s" % segment
        config.save_account("A", {"refresh_token": "start"})
        config.save_login_credentials("A", token, "hw")
        state = refresh_token_state("A", now=now)
        self.assertTrue(state.has_token)
        self.assertTrue(state.needs_check)
        self.assertIsNone(state.expires_at)
        self.assertIsNone(state.renew_at)
        self.assertFalse(state.expired)

    def test_a_due_refresh_token_is_rotated(self):
        now = time.time()
        lifetime = 3600
        refresh = refresh_jwt(int(now) - 3000, lifetime)
        config.save_account("A", {"refresh_token": "start"})
        config.save_manual_credentials("A", refresh, "hw",
                                       access_expires_at=now + 3600)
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

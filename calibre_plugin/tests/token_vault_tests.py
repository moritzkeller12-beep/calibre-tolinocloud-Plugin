"""Der gemeinsame Token-Vault: Rotation, Persistenz, Keep-alive, Relogin.

Der Vault spricht einen Loopback-Token-Endpunkt an (echte Sockets) und
schreibt in einen echten Einstellungsspeicher; geprüft wird, was nach einem
Tausch im Konto steht und was bei Ablehnung oder belegtem Lock passiert.
"""
import contextlib
import json
import os
import threading
import time
from urllib.parse import parse_qs

from .. import config
from ..errors import TolinoAuthError, TolinoError
from ..token_vault import (TOKEN_VAULT, check_stored_login,
                           start_token_keepalive, stop_token_keepalive)
from ..tolino import BUSY_MESSAGE, TolinoClient
from ._support import (JSON_HEADERS, LocalHTTP, PreferencesCase,
                       break_settings, jwt_token, local_tolino_endpoints)


class TokenServer:
    """Token-Endpunkt, der bei jedem Tausch einen neuen Token ausgibt."""

    def __init__(self, rejected=()):
        self.rejected = set(rejected)
        self.count = 0
        self.server = LocalHTTP(self.respond)

    def respond(self, method, path, headers, payload):
        form = parse_qs((payload or b"").decode("utf-8"))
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
    """Frischer Einstellungsspeicher je Test."""

    @contextlib.contextmanager
    def vault(self, server):
        with server.server as running, local_tolino_endpoints(running.origin):
            yield running


class LoginTests(VaultCase):
    """Ein Login tauscht genau einen Token und schreibt die Rotation zurück."""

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

    def test_a_generated_hardware_id_that_cannot_be_stored_stops_the_login(self):
        server = TokenServer()
        config.save_account("A", {"refresh_token": "start"})
        break_settings(self)
        with self.vault(server):
            with self.assertRaises(TolinoError) as caught:
                TOKEN_VAULT.login("A")
        self.assertIn("Geräte-ID", str(caught.exception))
        self.assertEqual([], server.server.requests)

    def test_an_account_without_a_token_never_calls_the_server(self):
        server = TokenServer()
        config.save_account("A", {"hardware_id": "hw"})
        with self.vault(server):
            with self.assertRaises(TolinoAuthError) as caught:
                TOKEN_VAULT.login("A")
        self.assertEqual("A01", caught.exception.code)
        self.assertIn("Noch nicht angemeldet", str(caught.exception))
        self.assertEqual([], server.server.requests)

    def test_a_rejected_token_is_cleared(self):
        server = TokenServer(rejected={"verloren"})
        config.save_account("A", {"refresh_token": "verloren"})
        with self.vault(server):
            with self.assertRaises(TolinoAuthError) as caught:
                TOKEN_VAULT.login("A")
        self.assertEqual("A01", caught.exception.code)
        self.assertEqual("", config.account_summary("A")["refresh_token"])

    def test_the_exchange_itself_refuses_unreadable_settings(self):
        """Auch ohne Keep-alive-Vorpruefung darf kein Token verbrannt werden."""
        server = TokenServer()
        config.save_account("A", {"refresh_token": "start",
                                  "hardware_id": "hw-A"})
        break_settings(self)
        with self.vault(server):
            with self.assertRaises(TolinoError):
                TOKEN_VAULT.login("A")
        self.assertEqual([], server.server.requests)
        self.assertEqual("start", config.account_summary("A")["refresh_token"])

    def test_relogin_does_not_use_a_token_of_another_partner(self):
        """Der Token gilt fuer den Buchhaendler des Kontos, nicht den Client."""
        server = TokenServer()
        config.save_account("A", {"refresh_token": "start", "partner_id": 2,
                                  "hardware_id": "hw-A"})
        client = TolinoClient(1, "hw-A", refresh="start")
        client.account_name = "A"
        with self.vault(server):
            with self.assertRaises(TolinoAuthError) as caught:
                TOKEN_VAULT.relogin(client)
        self.assertEqual("A01", caught.exception.code)
        self.assertEqual([], server.server.requests)
        self.assertEqual("start", config.account_summary("A")["refresh_token"])

    def test_a_stored_access_token_spares_the_exchange_without_writes(self):
        """Der gueltige Access-Token braucht weder Netz noch Schreibrecht."""
        server = TokenServer()
        config.save_account("A", {"refresh_token": "start", "hardware_id": "hw",
                                  "access_token": "acc-gut",
                                  "access_expires_at": time.time() + 1800})
        break_settings(self)
        with self.vault(server):
            client = TOKEN_VAULT.login("A")
        self.assertEqual("acc-gut", client.access)
        self.assertEqual([], server.server.requests)

    def test_login_and_relogin_hold_the_rotation_lock_during_the_exchange(self):
        """Der Netzaufruf haelt die Rotationssperre, nicht die Einstellungen."""
        try:
            import fcntl
        except ImportError:
            self.skipTest("keine POSIX-Dateisperre")
        probes = []

        class LockProbeServer(TokenServer):
            def respond(inner, *request):
                lock_path = str(config.PREFERENCES.file_path) + ".rotation.lock"
                with open(lock_path, "a+b") as handle:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError:
                        probes.append("locked")
                    else:
                        probes.append("free")
                return super().respond(*request)

        server = LockProbeServer()
        config.save_account("A", {"refresh_token": "start", "hardware_id": "hw"})
        with self.vault(server):
            client = TOKEN_VAULT.login("A")
            TOKEN_VAULT.relogin(client)
        self.assertEqual(2, len(server.server.requests))
        self.assertEqual(["locked", "locked"], probes)

    def start_blocking_exchange(self):
        """Login gegen einen Server, der im Tausch auf ``release`` wartet."""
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

    def test_settings_stay_free_and_writable_during_the_exchanges(self):
        """Lesen und Schreiben warten nie auf Login oder Relogin.

        Mit der alten gemeinsamen Sperre haenge beides bis zum Ende des
        Tauschs; die Frist macht das zum Fehlschlag. Nach dem Tausch darf
        ein unschreibbarer Speicher keinen weiteren Tausch ausloesen.
        """
        server, login_thread, inside, release, results = (
            self.start_blocking_exchange())

        def blocked_write(hardware):
            """Schreiben, waehrend der Tausch im Netz haengt."""
            done = threading.Event()

            def write():
                results["read"] = config.settings()["active_account"]
                results["hardware"] = config.save_hardware_id("A", hardware)
                done.set()

            threading.Thread(target=write, daemon=True).start()
            self.assertTrue(done.wait(2))

        def relogin():
            try:
                results["relogin"] = TOKEN_VAULT.relogin(results["client"])
            except Exception as exc:
                results["relogin_error"] = exc

        with self.vault(server):
            login_thread.start()
            self.assertTrue(inside.wait(5))
            blocked_write("hw-2")
            release.set()
            login_thread.join(5)
            self.assertNotIn("error", results)
            self.assertEqual("rot-1", results["login"])
            self.assertEqual(("A", True), (results["read"],
                                           results["hardware"]))
            self.assertEqual("hw-2",
                             config.account_summary("A")["hardware_id"])

            # Derselbe Nachweis fuer den Relogin: der Client kennt rot-1,
            # getauscht wird der inzwischen gespeicherte Stand.
            inside.clear()
            release.clear()
            relogin_thread = threading.Thread(target=relogin, daemon=True)
            relogin_thread.start()
            self.assertTrue(inside.wait(5))
            blocked_write("hw-3")
            release.set()
            relogin_thread.join(5)
            self.assertNotIn("relogin_error", results)
            self.assertEqual("rot-2", results["relogin"])
            self.assertEqual(("A", True), (results["read"],
                                           results["hardware"]))
            self.assertEqual("hw-3",
                             config.account_summary("A")["hardware_id"])

            # Unschreibbare Einstellungen duerfen auch beim Relogin keinen
            # dritten Tausch ausloesen.
            break_settings(self)
            with self.assertRaises(TolinoError):
                TOKEN_VAULT.relogin(results["client"])
            self.assertEqual(2, len(server.server.requests))
            self.assertEqual("rot-2",
                             config.account_summary("A")["refresh_token"])

    def test_a_late_rotation_does_not_overwrite_a_newer_token(self):
        """Abmelden oder neuer Login waehrend des Tauschs gewinnt."""
        server, login_thread, inside, release, results = (
            self.start_blocking_exchange())
        with self.vault(server):
            login_thread.start()
            self.assertTrue(inside.wait(5))
            self.assertTrue(config.save_refresh_token("A", "parallel"))
            release.set()
            login_thread.join(5)
        self.assertIsInstance(results.get("error"), TolinoAuthError)
        self.assertEqual("parallel",
                         config.account_summary("A")["refresh_token"])
        # Der abgelehnte Tausch hat auch keinen Access-Token hinterlassen.
        self.assertEqual("", config.account_tokens("A")["access_token"])

    def test_a_rejected_token_is_retried_with_a_newer_stored_one(self):
        # Der Vault haengt dem Client den einen Lesepfad an. Hier vergisst
        # der Client absichtlich eine Rotation -- der gespeicherte Token
        # gilt, der abgelehnte wird genau einmal durch ihn ersetzt.
        server = TokenServer()
        config.save_account("A", {"refresh_token": "start", "hardware_id": "hw"})
        with self.vault(server):
            client = TOKEN_VAULT.login("A")
            self.assertEqual("rot-1",
                             config.account_summary("A")["refresh_token"])
            # Der erste Token gilt nicht mehr; der Client "vergaß" die
            # Rotation und laeuft deshalb in die Ablehnung.
            server.rejected.add("start")
            client.refresh = "start"
            self.assertEqual("rot-2", client._login())
        self.assertEqual(["start", "rot-1"], server.used_tokens[-2:])
        self.assertEqual("rot-2", config.account_summary("A")["refresh_token"])

    def test_a_harvested_token_is_stamped_with_its_issue_time(self):
        # Aus dem Browser uebernommene Token sind schon aelter als der Lauf;
        # fuer den Takt zaehlt die Ausstellung, nicht das Speichern.
        now = time.time()
        config.save_account("A", {"hardware_id": "hw"})
        config.save_refresh_token("A", jwt_token({"iat": int(now) - 600,
                                                 "exp": int(now) + 1200}))
        stamp = config.account_tokens("A")["refresh_rotated_at"]
        self.assertAlmostEqual(now - 600, stamp, delta=5)

    def test_the_settings_file_is_private(self):
        if os.name == "nt":
            self.skipTest("POSIX-Rechte")
        config.save_account("A", {"refresh_token": "tok-A"})
        mode = os.stat(config.PREFERENCES.file_path).st_mode & 0o777
        self.assertEqual(0o600, mode)

    def test_relogin_uses_the_token_saved_in_the_meantime(self):
        # Der Client kennt nach dem Login nur rot-1; der Server lehnt genau
        # diesen ab. Nur der inzwischen NEUER gespeicherte Token kommt durch.
        server = TokenServer(rejected={"rot-1"})
        config.save_account("A", {"refresh_token": "start"})
        with self.vault(server):
            client = TOKEN_VAULT.login("A")
            self.assertEqual("rot-1", client.refresh)
            config.save_refresh_token("A", "rot-1-neu")
            self.assertEqual("rot-2", TOKEN_VAULT.relogin(client))
        self.assertEqual(["start", "rot-1-neu"], server.used_tokens)
        self.assertEqual("rot-2", config.account_summary("A")["refresh_token"])


class LockTests(VaultCase):
    """Der gemeinsame Lock schützt den Einmal-Token; belegt ist kein Fehler."""

    def test_a_busy_vault_reports_busy_instead_of_failing(self):
        server = TokenServer()
        config.save_account("A", {"refresh_token": "start"})
        with self.vault(server):
            TOKEN_VAULT._lock.acquire()
            try:
                with self.assertRaises(TolinoAuthError) as caught:
                    TOKEN_VAULT.login("A", lock_timeout=0)
                self.assertEqual("S91", caught.exception.code)
                self.assertEqual(BUSY_MESSAGE, str(caught.exception))
                self.assertEqual(("busy", ""),
                                 check_stored_login("A", lock_timeout=0))
            finally:
                TOKEN_VAULT._lock.release()
        self.assertEqual([], server.server.requests)

    def test_a_stored_login_is_checked_through_the_vault(self):
        server = TokenServer(rejected={"abgelehnt"})
        config.save_account("gut", {"refresh_token": "start"})
        config.save_account("schlecht", {"refresh_token": "abgelehnt"})
        with self.vault(server):
            self.assertEqual(("valid", ""), check_stored_login("gut"))
            status, message = check_stored_login("schlecht")
        self.assertEqual("invalid", status)
        self.assertIn("abgelehnt", message)
        self.assertNotIn("abgelehnt", config.account_summary("schlecht")
                         ["refresh_token"])


class KeepaliveTests(VaultCase):
    """Der Keep-alive erneuert nur Konten mit Token und meldet deren Anzahl."""

    def test_every_saved_account_is_rotated_once(self):
        server = TokenServer()
        config.save_account("A", {"refresh_token": "tok-A"})
        config.save_account("B", {"refresh_token": "tok-B"})
        config.save_account("ohne", {"hardware_id": "hw"})
        with self.vault(server):
            self.assertEqual((2, 0), TOKEN_VAULT.keepalive_refresh())
        self.assertEqual("rot-1", config.account_summary("A")["refresh_token"])
        self.assertEqual("rot-2", config.account_summary("B")["refresh_token"])
        self.assertEqual("", config.account_summary("ohne")["refresh_token"])
        self.assertEqual(["tok-A", "tok-B"], server.used_tokens)

    def test_one_failing_account_does_not_stop_the_others(self):
        server = TokenServer(rejected={"tok-A"})
        config.save_account("A", {"refresh_token": "tok-A"})
        config.save_account("B", {"refresh_token": "tok-B"})
        with self.vault(server):
            self.assertEqual((1, 1), TOKEN_VAULT.keepalive_refresh())
        self.assertEqual("", config.account_summary("A")["refresh_token"])
        self.assertEqual("rot-1", config.account_summary("B")["refresh_token"])

    def test_an_unreadable_settings_file_rotates_nothing(self):
        server = TokenServer()
        config.save_account("A", {"refresh_token": "tok-A",
                                  "hardware_id": "hw-A"})
        with open(config.PREFERENCES.file_path, "w", encoding="utf-8") as handle:
            handle.write('{"accounts": [')
        with self.vault(server):
            self.assertEqual((0, 1), TOKEN_VAULT.keepalive_refresh())
        # Ein Token, dessen Rotation nicht gespeichert werden kann, darf gar
        # nicht erst eingeloest werden -- und das Konto bleibt unangetastet.
        self.assertEqual([], server.server.requests)
        account = config.account_summary("A")
        self.assertEqual("tok-A", account["refresh_token"])
        self.assertEqual("hw-A", account["hardware_id"])

    def test_settings_that_break_mid_round_stop_the_next_exchange(self):
        config.save_account("A", {"refresh_token": "tok-A", "hardware_id": "a"})
        config.save_account("B", {"refresh_token": "tok-B", "hardware_id": "b"})
        path = config.PREFERENCES.file_path

        class InterruptedStoreServer(TokenServer):
            def respond(self, *request):
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write('{"accounts": [')
                return super().respond(*request)

        server = InterruptedStoreServer()
        with self.vault(server):
            self.assertEqual((0, 2), TOKEN_VAULT.keepalive_refresh())
        self.assertEqual(["tok-A"], server.used_tokens)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual('{"accounts": [', handle.read())

    def test_an_account_with_a_fresh_access_token_is_skipped(self):
        server = TokenServer()
        now = time.time()
        config.save_account("A", {
            "refresh_token": jwt_token({"iat": int(now),
                                        "exp": int(now) + 3600}),
            "refresh_rotated_at": now, "hardware_id": "hw",
            "access_token": "acc-gut", "access_expires_at": now + 1800})
        with self.vault(server):
            self.assertEqual((0, 0), TOKEN_VAULT.keepalive_refresh(
                only_due=True))
        self.assertEqual([], server.server.requests)

    def test_a_due_account_is_rotated_even_with_a_valid_access_token(self):
        """Der Keep-alive tauscht den faelligen Refresh-Token wirklich."""
        server = TokenServer()
        now = time.time()
        token = jwt_token({"iat": int(now) - 3600, "exp": int(now) + 300})
        config.save_account("A", {
            "refresh_token": token, "refresh_rotated_at": now - 3600,
            "hardware_id": "hw", "access_token": "acc-gut",
            "access_expires_at": now + 1800})
        self.assertEqual(0, TOKEN_VAULT.due_in("A"))
        with self.vault(server):
            self.assertEqual((1, 0), TOKEN_VAULT.keepalive_refresh(
                only_due=True))
        self.assertEqual([token], server.used_tokens)
        self.assertEqual("rot-1", config.account_summary("A")["refresh_token"])

    def test_the_round_follows_the_token_lifetime(self):
        now = time.time()
        config.save_account("A", {
            "refresh_token": jwt_token({"iat": int(now),
                                        "exp": int(now) + 3600}),
            "refresh_rotated_at": now})
        # Ein Fuenftel Vorlauf waere 48 Minuten -- die Obergrenze gewinnt.
        self.assertAlmostEqual(45 * 60, TOKEN_VAULT.next_delay(45 * 60), delta=5)
        config.save_account("B", {
            "refresh_token": jwt_token({"iat": int(now),
                                        "exp": int(now) + 600}),
            "refresh_rotated_at": now})
        # Kurze Laufzeit bestimmt den Takt: nach 8 Minuten ist B faellig.
        self.assertAlmostEqual(8 * 60, TOKEN_VAULT.next_delay(45 * 60), delta=5)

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

"""Konten und Tokens: Trennung, Rotation und verspaetete Rueckmeldungen."""

import copy
from unittest.mock import patch

from .. import config
from ..library import read_book_states, write_book_states
from ._support import CalibreDatabase, PreferencesCase


class AccountTests(PreferencesCase):

    def test_accounts_keep_their_tokens_apart(self):
        config.save_account("A", {"refresh_token": "tok-A"}, active="A")
        config.save_account("B", {"refresh_token": "tok-B"})
        self.assertEqual("tok-A", config.account_summary("A")["refresh_token"])
        self.assertEqual("tok-B", config.account_summary("B")["refresh_token"])
        account = config.account_by_name("A")
        self.assertEqual("A", account["name"])
        self.assertEqual("A", config.settings()["active_account"])


class BookStateTests(PreferencesCase):

    def setUp(self):
        super().setUp()
        config.save_account("A", {"refresh_token": "tok-A"})
        config.save_account("B", {"refresh_token": "tok-B"})
        self.database = CalibreDatabase()

    def test_book_states_live_in_the_library_and_are_separate_per_account(self):
        state_a = {"b1": {"tolino_id": "d1", "calibre_id": 1}}
        state_b = {"b2": {"tolino_id": "d2"}}
        self.assertTrue(config.save_book_state(self.database, "A", state_a, {}))
        self.assertTrue(config.save_book_state(self.database, "B", state_b, {}))
        self.assertEqual(state_a, config.load_book_state(self.database, "A"))
        self.assertEqual(state_b, config.load_book_state(self.database, "B"))
        self.assertEqual("tok-A", config.account_summary("A")["refresh_token"])
        # Kopie der Bibliothek (metadata.db): der Stand reist mit.
        copied = CalibreDatabase()
        copied.api.prefs = copy.deepcopy(self.database.api.prefs)
        self.assertEqual(state_a, config.load_book_state(copied, "A"))
        # Ein fremder Bibliotheksstand wird nicht in die globalen
        # Einstellungen geschrieben.
        accounts = config.PREFERENCES.get("accounts", [])
        self.assertTrue(all("state" not in item for item in accounts))

    def test_forgetting_account_state_removes_only_that_account(self):
        state_a = {"b1": {"tolino_id": "d1"}}
        state_b = {"b2": {"tolino_id": "d2"}}
        config.save_book_state(self.database, "A", state_a, {})
        config.save_book_state(self.database, "B", state_b, {})
        self.assertTrue(config.forget_book_state(self.database, "A"))
        self.assertEqual({}, config.load_book_state(self.database, "A"))
        self.assertEqual(state_b, config.load_book_state(self.database, "B"))

    def test_a_failed_library_write_returns_false(self):
        self.database.api.pref_fail = True
        self.assertFalse(config.save_book_state(
            self.database, "A", {"b1": {"tolino_id": "d1"}}, {}))
        self.assertEqual({}, config.load_book_state(self.database, "A"))

    def test_real_0_1_10_settings_migrate_into_the_library(self):
        legacy = {"b1": {"tolino_id": "d1", "calibre_id": 1,
                         "reading": {"read": True}}}
        # Einstellungen, wie Version 0.1.10 sie geschrieben hat.
        dict.clear(config.PREFERENCES)
        dict.update(config.PREFERENCES, {
            "accounts": [{"name": "A", "partner_id": 4,
                          "hardware_id": "hw-0.1.10",
                          "refresh_token": "tok-A",
                          "refresh_rotated_at": 1700000000,
                          "access_token": "acc-A",
                          "access_expires_at": 1700003600,
                          "state": copy.deepcopy(legacy)}],
            "active_account": "A",
        })
        config.PREFERENCES.commit()
        # Ein Kontoschreiben vor der Uebernahme darf den alten Stand nicht
        # loeschen (bisher geschah genau das).
        self.assertTrue(config.save_account(
            "A", {"hardware_id": "hw-neu"}, active="A"))
        record = next(item for item in config.PREFERENCES.get("accounts", [])
                      if item.get("name") == "A")
        self.assertEqual(legacy, record.get("state"))
        # Scheitert das Schreiben in die Bibliothek, bleibt der alte Stand.
        self.database.api.pref_fail = True
        with self.assertRaises(OSError):
            config.load_book_state(self.database, "A")
        record = next(item for item in config.PREFERENCES.get("accounts", [])
                      if item.get("name") == "A")
        self.assertEqual(legacy, record.get("state"))
        self.database.api.pref_fail = False
        self.assertEqual(legacy, config.load_book_state(self.database, "A"))
        record = next(item for item in config.PREFERENCES.get("accounts", [])
                      if item.get("name") == "A")
        self.assertNotIn("state", record)
        self.assertEqual(legacy, config.load_book_state(self.database, "A"))
        self.assertEqual("tok-A", config.account_summary("A")["refresh_token"])

    def test_0_1_11_library_state_keyed_by_name_moves_to_the_account_id(self):
        legacy = {"b1": {"tolino_id": "d1"}}
        dict.clear(config.PREFERENCES)
        dict.update(config.PREFERENCES, {
            "accounts": [{"name": "A", "refresh_token": "tok-A"}],
            "active_account": "A",
        })
        config.PREFERENCES.commit()
        write_book_states(self.database, {"A": legacy})
        self.assertEqual(legacy, config.load_book_state(self.database, "A"))
        states = read_book_states(self.database)
        self.assertNotIn("A", states)
        self.assertEqual(legacy, states[config.account_state_key("A")])

    def test_a_new_account_with_the_same_name_does_not_inherit_old_state(self):
        state_a = {"b1": {"tolino_id": "d1"}}
        old_key = config.account_state_key("A")
        other = CalibreDatabase()
        self.assertTrue(config.save_book_state(other, "A", state_a, {}))
        self.assertTrue(config.save_book_state(
            self.database, "A", state_a, {}))
        self.assertTrue(config.remove_account("A"))
        self.assertTrue(config.forget_book_state(
            self.database, "A", key=old_key))
        self.assertEqual({}, config.load_book_state(self.database, "A"))
        self.assertTrue(config.save_account("A", {"refresh_token": "tok-A2"}))
        self.assertNotEqual(old_key, config.account_state_key("A"))
        self.assertTrue(config.forget_book_state(
            self.database, "A", key=old_key))
        self.assertEqual({}, config.load_book_state(self.database, "A"))
        # Die andere Bibliothek behaelt den alten Eintrag unter der alten ID;
        # das neue Konto erbt ihn nicht.
        self.assertEqual(state_a, read_book_states(other)[old_key])
        self.assertEqual({}, config.load_book_state(other, "A"))

    def test_a_state_save_merges_local_changes_into_the_current_copy(self):
        initial = {"b1": {"tolino_id": "alt", "calibre_id": 1,
                          "reading": {"read": True}}}
        self.assertTrue(config.save_book_state(self.database, "A", initial, {}))
        base = {"b1": {"tolino_id": "alt", "calibre_id": 1,
                       "reading": {"read": False}}}
        self.assertTrue(config.save_book_state(
            self.database, "A",
            {"b1": {"tolino_id": "alt", "calibre_id": 2,
                    "reading": {"read": False}}}, base))
        self.assertEqual({"tolino_id": "alt", "calibre_id": 2,
                          "reading": {"read": True}},
                         config.load_book_state(self.database, "A")["b1"])

        fresh = CalibreDatabase()
        self.assertTrue(config.save_book_state(
            fresh, "A",
            {"b1": {"tolino_id": "alt", "reading": {"read": True},
                    "collections": ["Serie"], "meta_verified_fp": "fp"}}, {}))
        # Nur die alte Kopie ist gespeichert; lokal ersetzt ein Upload sie.
        base = {"b1": {"tolino_id": "alt"}}
        self.assertTrue(config.save_book_state(
            fresh, "A", {"b1": {"tolino_id": "neu"}}, base))
        self.assertEqual({"tolino_id": "neu"},
                         config.load_book_state(fresh, "A")["b1"])


class ColumnsHintTests(PreferencesCase):

    def test_columns_hint_is_shown_until_acknowledged(self):
        self.assertTrue(config.columns_hint_pending())
        with patch.object(config.PREFERENCES, "commit",
                          side_effect=PermissionError("gesperrt")):
            self.assertFalse(config.remember_columns_hint())
        self.assertTrue(config.columns_hint_pending())
        self.assertTrue(config.remember_columns_hint())
        self.assertFalse(config.columns_hint_pending())


class TokenTests(PreferencesCase):


    def test_a_locked_settings_file_reports_failure_instead_of_raising(self):
        config.save_account("A", {"refresh_token": "tok-A"})
        locked = patch.object(config.PREFERENCES, "commit",
                              side_effect=PermissionError("gesperrt"))
        with locked:
            self.assertFalse(config.save_refresh_token("A", "tok-B"))
            self.assertFalse(config.set_active_account("A"))
        self.assertEqual("tok-A", config.account_summary("A")["refresh_token"])

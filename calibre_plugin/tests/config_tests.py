"""Konten und Tokens: Trennung, Rotation und verspaetete Rueckmeldungen."""

from unittest.mock import patch

from .. import config
from ._support import PreferencesCase


class AccountTests(PreferencesCase):

    def test_accounts_keep_their_tokens_and_state_apart(self):
        config.save_account("A", {"refresh_token": "tok-A",
                                  "state": {"b1": {"tolino_id": "d1"}}},
                            active="A")
        config.save_account("B", {"refresh_token": "tok-B",
                                  "state": {"b2": {"tolino_id": "d2"}}})
        self.assertEqual("tok-A", config.account_summary("A")["refresh_token"])
        self.assertEqual({"b1": {"tolino_id": "d1"}},
                         config.account_by_name("A")["state"])
        self.assertEqual({"b2": {"tolino_id": "d2"}},
                         config.account_by_name("B")["state"])
        self.assertEqual("A", config.settings()["active_account"])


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

    def test_a_state_save_merges_local_changes_into_the_current_copy(self):
        config.save_account("A", {"refresh_token": "tok-A", "state": {
            "b1": {"tolino_id": "alt", "calibre_id": 1,
                   "reading": {"read": True}}}})
        base = {"b1": {"tolino_id": "alt", "calibre_id": 1,
                       "reading": {"read": False}}}
        self.assertTrue(config.save_state(
            "A", {"b1": {"tolino_id": "alt", "calibre_id": 2,
                         "reading": {"read": False}}}, base))
        self.assertEqual({"tolino_id": "alt", "calibre_id": 2,
                          "reading": {"read": True}},
                         config.account_by_name("A")["state"]["b1"])

        config.save_account("A", {"state": {
            "b1": {"tolino_id": "alt", "reading": {"read": True},
                   "collections": ["Serie"],
                   "meta_verified_fp": "fp"}}})
        # Nur die alte Kopie ist gespeichert; lokal ersetzt ein Upload sie.
        base = {"b1": {"tolino_id": "alt"}}
        self.assertTrue(config.save_state(
            "A", {"b1": {"tolino_id": "neu"}}, base))
        self.assertEqual({"tolino_id": "neu"},
                         config.account_by_name("A")["state"]["b1"])

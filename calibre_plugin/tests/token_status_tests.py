"""Reine Text- und Statuslogik des Refresh-Token-Zustands."""
import time
import unittest

from ..token_status import (CHECK_STATUS, EXPIRED_LOGIN_STATUS, format_moment,
                            idle_status, logged_in, token_info_text)
from ..token_vault import TokenState


class TokenStatusTests(unittest.TestCase):

    def test_without_token_there_is_no_text(self):
        self.assertEqual("", token_info_text(TokenState(), time.time()))
        self.assertEqual("Nicht angemeldet.", idle_status(TokenState(), False))
        self.assertFalse(logged_in(TokenState(), False))
        self.assertTrue(logged_in(TokenState(), True))

    def test_unknown_lifetime_explains_the_missing_plan(self):
        now = time.time()
        text = token_info_text(TokenState(has_token=True), now)
        self.assertIn("Ablauf des Refresh-Tokens: unbekannt", text)
        self.assertIn("Nächste geplante Erneuerung: nicht planbar", text)
        self.assertIn("Hinweis: Es ist keine geplante Erneuerung möglich",
                      text)
        self.assertIn("bitte den Zugang bei Bedarf neu anmelden", text)

    def test_exp_only_without_iat_shows_warning_and_action(self):
        now = time.time()
        expires = now + 3600
        state = TokenState(has_token=True, expires_at=expires)
        text = token_info_text(state, now)
        self.assertIn("Ablauf des Refresh-Tokens: "
                      + format_moment(expires) + " (läuft bald ab)", text)
        self.assertIn("nicht planbar", text)
        self.assertIn("Hinweis:", text)

    def test_near_expiry_with_planned_renewal_names_the_plan(self):
        now = time.time()
        expires, renew = now + 3600, now + 600
        state = TokenState(has_token=True, expires_at=expires,
                           renew_at=renew, due_in=600.0)
        text = token_info_text(state, now)
        self.assertIn("(Erneuerung geplant)", text)
        self.assertIn("Nächste geplante Erneuerung: "
                      + format_moment(renew), text)
        self.assertNotIn("Hinweis:", text)

    def test_due_renewal_is_marked_and_warns_before_expiry(self):
        now = time.time()
        state = TokenState(has_token=True, expires_at=now + 100,
                           renew_at=now - 10, due_in=0.0)
        text = token_info_text(state, now)
        self.assertIn("(läuft bald ab)", text)
        self.assertIn("Nächste geplante Erneuerung: jetzt fällig", text)
        self.assertNotIn("Hinweis:", text)

    def test_warning_scales_with_token_lifetime(self):
        now = time.time()
        hourly = TokenState(has_token=True, expires_at=now + 3600,
                            renew_at=now + 2880, due_in=2880.0,
                            lifetime=3600)
        text = token_info_text(hourly, now)
        self.assertNotIn("läuft bald ab", text)
        self.assertNotIn("(Erneuerung geplant)", text)

    def test_distant_expiry_without_plan_has_no_near_warning(self):
        now = time.time()
        state = TokenState(has_token=True,
                           expires_at=now + 30 * 86400)
        text = token_info_text(state, now)
        self.assertNotIn("läuft bald ab", text)
        self.assertNotIn("(Erneuerung geplant)", text)
        self.assertIn("nicht planbar", text)
        self.assertIn("Hinweis:", text)

    def test_expired_state_shows_reason_without_action_hint(self):
        now = time.time()
        state = TokenState(has_token=True, expires_at=now - 10,
                           expired=True)
        text = token_info_text(state, now)
        self.assertIn("(abgelaufen)", text)
        self.assertIn("nicht mehr möglich", text)
        self.assertNotIn("Hinweis:", text)
        self.assertEqual(EXPIRED_LOGIN_STATUS, idle_status(state, False))

    def test_needs_check_state_is_visible_and_actionable(self):
        now = time.time()
        state = TokenState(has_token=True, needs_check=True)
        self.assertEqual(CHECK_STATUS, idle_status(state, False))
        self.assertTrue(logged_in(state, False))
        text = token_info_text(state, now)
        self.assertIn("zeitlich unklar", text)
        self.assertIn("bitte die Verbindung prüfen", text)

    def test_format_moment_falls_back_for_invalid_timestamp(self):
        self.assertEqual("unbekannt", format_moment(10 ** 30))

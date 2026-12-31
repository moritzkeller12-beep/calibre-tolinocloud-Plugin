"""Dashboard-Anzeige, Ablaufstatus und Timer fuer den Refresh-Token."""
import time
from unittest.mock import patch

from .. import config
from ..token_status import CHECK_STATUS, format_moment
from ..tolino import BUSY_MESSAGE
from ._support import UiCase, make_dashboard, refresh_jwt


class DashboardTokenInfoTests(UiCase):

    def dashboard(self):
        dashboard = make_dashboard(self)
        dashboard.account_name = "A"
        return dashboard

    def store_token(self, refresh, rotated_at=None):
        config.save_account("A", {"refresh_token": "start"})
        config.save_manual_credentials(
            "A", refresh, "hw", access_token="acc",
            access_expires_at=time.time() - 60)
        if rotated_at is not None:
            config.save_account("A", {
                "refresh_rotated_at": 0,
                "refresh_anchor_basis": "token",
                "refresh_anchor_at": rotated_at})

    def assert_expired(self, dashboard):
        self.assertEqual("Anmeldung abgelaufen – bitte neu anmelden.",
                         dashboard.status.text())
        self.assertIn("#b00020", dashboard.status.styleSheet())
        self.assertFalse(dashboard.primary.isEnabled())
        self.assertEqual("Bei tolino anmelden",
                         dashboard.login_button.text())
        self.assertIn("(abgelaufen)", dashboard.token_info.text())
        self.assertIn("#b00020", dashboard.token_info.styleSheet())

    def expiring_dashboard(self):
        lifetime = 3600
        refresh = refresh_jwt(time.time() - lifetime + 0.5, lifetime)
        self.store_token(refresh)
        dashboard = self.dashboard()
        self.addCleanup(dashboard._token_timer.stop)
        dashboard.update_status()
        return dashboard

    def test_dashboard_shows_expiry_and_planned_renewal_from_config(self):
        now = time.time()
        lifetime, age = 3600, 2800
        self.store_token(refresh_jwt(int(now) - age, lifetime),
                         rotated_at=int(now) - age)
        margin = max(120, int(lifetime * 0.2))
        expires_at = int(now) - age + lifetime
        renew_at = expires_at - margin
        dashboard = self.dashboard()
        dashboard.update_status()
        text = dashboard.token_info.text()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        self.assertEqual("", dashboard.status.styleSheet())
        self.assertTrue(dashboard.primary.isEnabled())
        self.assertFalse(dashboard.token_info.isHidden())
        self.assertIn("Ablauf des Refresh-Tokens: "
                      + format_moment(expires_at), text)
        self.assertIn("Nächste geplante Erneuerung: "
                      + format_moment(renew_at), text)
        self.assertIn("(Erneuerung geplant)", text)
        self.assertNotIn("Hinweis:", text)
        self.assertEqual("", dashboard.token_info.styleSheet())
        self.assertTrue(dashboard._token_timer.isActive())
        dashboard.close()
        self.assertFalse(dashboard._token_timer.isActive())

    def test_distant_expiry_has_no_warning(self):
        now = time.time()
        lifetime, age = 30 * 86400, 100
        self.store_token(refresh_jwt(int(now) - age, lifetime),
                         rotated_at=int(now) - age)
        dashboard = self.dashboard()
        dashboard.update_status()
        text = dashboard.token_info.text()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        self.assertNotIn("läuft bald ab", text)
        self.assertNotIn("Hinweis:", text)
        dashboard.close()

    def test_needs_check_status_resolves_after_successful_check(self):
        now = time.time()
        config.save_account("A", {
            "refresh_token": refresh_jwt(int(now) - 7200, 3600)})
        dashboard = self.dashboard()
        dashboard.update_status()
        self.assertEqual(CHECK_STATUS, dashboard.status.text())
        self.assertIn("zeitlich unklar", dashboard.token_info.text())
        dashboard.login_still_valid()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        dashboard._refresh_token_display()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        dashboard.close()

    def test_failed_save_of_check_confirmation_is_visible_and_kept(self):
        now = time.time()
        config.save_account("A", {
            "refresh_token": refresh_jwt(int(now) - 7200, 3600)})
        dashboard = self.dashboard()
        dashboard.update_status()
        self.assertEqual(CHECK_STATUS, dashboard.status.text())
        with patch.object(self.ui.dashboard, "mark_refresh_checked",
                          return_value=False):
            dashboard.login_still_valid()
        warning = self.ui.dashboard.CHECK_SAVE_WARNING
        self.assertEqual(warning, dashboard.status.text())
        self.assertFalse(dashboard._token_state().needs_check)
        dashboard._refresh_token_display()
        self.assertEqual(warning, dashboard.status.text())
        dashboard.close()

    def test_expired_refresh_token_disables_compare_and_asks_for_login(self):
        now = time.time()
        self.store_token(refresh_jwt(int(now) - 7200, 3600),
                         rotated_at=int(now) - 7200)
        dashboard = self.dashboard()
        dashboard.update_status()
        self.assert_expired(dashboard)
        self.assertIn("nicht mehr möglich", dashboard.token_info.text())
        self.assertNotIn("Hinweis:", dashboard.token_info.text())
        dashboard.close()

    def test_due_refresh_token_is_shown_as_due(self):
        now = time.time()
        lifetime = 3600
        margin = max(120, int(lifetime * 0.2))
        rotated = int(now) - (lifetime - margin + 10)
        self.store_token(refresh_jwt(rotated, lifetime),
                         rotated_at=rotated)
        dashboard = self.dashboard()
        dashboard.update_status()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        self.assertTrue(dashboard.primary.isEnabled())
        text = dashboard.token_info.text()
        self.assertIn("Nächste geplante Erneuerung: jetzt fällig", text)
        self.assertIn("(läuft bald ab)", text)
        dashboard.close()

    def test_legacy_account_without_rotation_stamp_gets_a_plan(self):
        now = time.time()
        lifetime, age = 3600, 100
        config.save_account("A", {
            "refresh_token": refresh_jwt(int(now) - age, lifetime)})
        dashboard = self.dashboard()
        dashboard.update_status()
        text = dashboard.token_info.text()
        self.assertNotIn("nicht planbar", text)
        self.assertIn("Nächste geplante Erneuerung: "
                      + format_moment(
                          int(now) - age + lifetime - max(
                              120, int(lifetime * 0.2))), text)
        dashboard.close()

    def test_unknown_lifetime_and_missing_token_are_explained(self):
        self.store_token("opaque")
        dashboard = self.dashboard()
        dashboard.update_status()
        text = dashboard.token_info.text()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        self.assertIn("Ablauf des Refresh-Tokens: unbekannt", text)
        self.assertIn("Nächste geplante Erneuerung: nicht planbar", text)
        self.assertIn("keine geplante Erneuerung möglich", text)
        self.assertIn("bitte den Zugang bei Bedarf neu anmelden", text)
        dashboard.close()

        config.save_account("A", {"refresh_token": ""})
        dashboard = self.dashboard()
        dashboard.update_status()
        self.assertEqual("Nicht angemeldet.", dashboard.status.text())
        self.assertFalse(dashboard.primary.isEnabled())
        self.assertTrue(dashboard.token_info.isHidden())
        self.assertEqual("", dashboard.token_info.text())
        dashboard.close()

    def test_dashboard_refreshes_schedule_after_rotation_and_clear(self):
        now = time.time()
        first_token = refresh_jwt(int(now) - 100, 3600)
        self.store_token(first_token, rotated_at=int(now) - 100)
        dashboard = self.dashboard()
        dashboard.update_status()
        first_text = dashboard.token_info.text()
        second_token = refresh_jwt(int(now) - 100, 7200)
        config.save_manual_credentials(
            "A", second_token, "hw", access_token="acc",
            access_expires_at=now + 3600)
        config.save_account("A", {
            "refresh_rotated_at": 0,
            "refresh_anchor_basis": "token",
            "refresh_anchor_at": int(now) - 100})
        dashboard._refresh_token_display()
        second_text = dashboard.token_info.text()
        self.assertNotEqual(first_text, second_text)
        self.assertIn(format_moment(int(now) + 7100), second_text)
        self.assertIn(format_moment(int(now) + 5660), second_text)
        config.clear_refresh_token_if_unchanged("A", second_token)
        dashboard._refresh_token_display()
        self.assertEqual("Nicht angemeldet.", dashboard.status.text())
        self.assertFalse(dashboard.primary.isEnabled())
        self.assertTrue(dashboard.token_info.isHidden())
        self.assertEqual("", dashboard.token_info.text())
        dashboard.close()

    def test_showing_dashboard_refreshes_expired_state(self):
        now = time.time()
        self.store_token(refresh_jwt(int(now) - 100, 3600),
                         rotated_at=int(now) - 100)
        dashboard = self.dashboard()
        dashboard.update_status()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        self.store_token(refresh_jwt(int(now) - 7200, 3600),
                         rotated_at=int(now) - 7200)
        dashboard.show()
        self.assert_expired(dashboard)
        dashboard.close()

    def test_activation_refreshes_expired_state(self):
        from PyQt6.QtWidgets import QApplication, QDialog
        now = time.time()
        self.store_token(refresh_jwt(int(now) - 100, 3600),
                         rotated_at=int(now) - 100)
        dashboard = self.dashboard()
        dashboard.show()
        dashboard.activateWindow()
        QApplication.processEvents()
        dashboard.update_status()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        self.store_token(refresh_jwt(int(now) - 7200, 3600),
                         rotated_at=int(now) - 7200)
        other = QDialog()
        self.addCleanup(other.close)
        other.show()
        other.activateWindow()
        QApplication.processEvents()
        dashboard.activateWindow()
        QApplication.processEvents()
        self.assert_expired(dashboard)
        other.close()
        dashboard.close()

    def test_expired_token_blocks_start_sync_without_waiting_for_timer(self):
        now = time.time()
        self.store_token(refresh_jwt(int(now) - 100, 3600),
                         rotated_at=int(now) - 100)
        dashboard = self.dashboard()
        dashboard.update_status()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        self.store_token(refresh_jwt(int(now) - 7200, 3600),
                         rotated_at=int(now) - 7200)
        dashboard.start_sync()
        self.assert_expired(dashboard)
        self.assertIn("nicht mehr möglich", dashboard.token_info.text())
        dashboard.close()

    def test_login_messages_clear_expired_status_style(self):
        now = time.time()
        self.store_token(refresh_jwt(int(now) - 7200, 3600),
                         rotated_at=int(now) - 7200)
        dashboard = self.dashboard()
        dashboard.update_status()
        self.assert_expired(dashboard)
        dashboard._begin_login("Bitte im Browserfenster anmelden …")
        self.assertEqual("Bitte im Browserfenster anmelden …",
                         dashboard.status.text())
        self.assertEqual("", dashboard.status.styleSheet())
        self.assertFalse(dashboard.primary.isEnabled())
        dashboard.login_check_busy()
        self.assertEqual(BUSY_MESSAGE, dashboard.status.text())
        self.assertEqual("", dashboard.status.styleSheet())
        dashboard.close()

    def test_expiry_disables_actions_without_overwriting_progress_message(self):
        from PyQt6.QtTest import QTest
        dashboard = self.expiring_dashboard()
        message = "Abgebrochen. Die tolino-Kopie bleibt unverändert."
        dashboard.status.setText(message)
        dashboard._token_timer.start(10)
        QTest.qWait(700)
        self.assertEqual(message, dashboard.status.text())
        self.assertFalse(dashboard.primary.isEnabled())
        self.assertEqual("Bei tolino anmelden",
                         dashboard.login_button.text())
        self.assertIn("#b00020", dashboard.token_info.styleSheet())
        dashboard.close()

    def test_timer_refreshes_status_when_token_expires(self):
        from PyQt6.QtTest import QTest
        dashboard = self.expiring_dashboard()
        self.assertEqual("Angemeldet.", dashboard.status.text())
        dashboard._token_timer.start(10)
        QTest.qWait(700)
        self.assert_expired(dashboard)
        dashboard.close()

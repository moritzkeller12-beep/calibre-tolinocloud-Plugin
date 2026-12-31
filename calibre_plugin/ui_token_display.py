"""Token-Anzeige, Timer und Button-Zustand fuer das Dashboard."""
import time

from qt.core import QTimer
from .ui_common import (COMPARE_BUTTON_TEXT, COMPARE_BUTTON_TIP,
                        LOGIN_BUTTON_TEXT, LOGIN_BUTTON_TIP,
                        _active_work_thread, _apply_busy)
from .token_vault import TokenState, refresh_token_state
from .token_status import (EXPIRED_LOGIN_STATUS, IDLE_STATUS_TEXTS,
                           idle_status as _idle_status,
                           logged_in as _logged_in,
                           token_info_text as _token_info_text)
from .tolino import RELOGIN


class TokenDisplayMixin:
    """Haelt Status, Ablaufanzeige und Aktionen aus demselben Zustand aktuell.

    Host-Vertrag: ``status``, ``primary``, ``login_button``, ``token_info``,
    ``account_name``, ``login_thread``; dazu ``update_status()``,
    ``_typed_refresh()`` und ``values()`` fuer Loginpfade.
    """

    def _set_status_style(self, expired):
        self.status.setStyleSheet("color: #b00020;" if expired else "")

    def _set_status(self, text, expired=None):
        """Einziger Statusweg: Text und Ablauffarbe immer zusammen setzen."""
        if expired is None:
            expired = text == EXPIRED_LOGIN_STATUS
        self._set_status_style(expired)
        self.status.setText(text)

    def _start_token_display(self):
        self._confirmed_accounts = set()
        self._token_timer = QTimer(self)
        self._token_timer.timeout.connect(self._refresh_token_display)
        self._token_timer.start(30 * 1000)

    def _token_state(self):
        """Einen Zustand für Status, Anzeige und Aktionen lesen."""
        if not self.account_name:
            return TokenState()
        state = refresh_token_state(self.account_name)
        if (state.needs_check
                and self.account_name in getattr(self, "_confirmed_accounts", ())):
            return state._replace(needs_check=False)
        return state

    def _refresh_token_display(self):
        """Anzeige und Ablaufstatus auffrischen, ohne Meldungen zu überschreiben."""
        if not hasattr(self, "token_info"):
            return
        state = self._token_state()
        typed = bool(self._typed_refresh())
        self._update_token_info(state, typed)
        login = self.login_thread
        if _active_work_thread(self) or (login is not None and login.isRunning()):
            return
        if self.status.text() in IDLE_STATUS_TEXTS:
            if self.status.text() != _idle_status(state, typed):
                self.update_status()
                return
            self._render_token_state(state, typed, False, self.status.text())
        else:
            self._set_status_style(False)
            self._apply_button_state(False, _logged_in(state, typed))

    def _render_token_state(self, state, typed, running=False,
                            status_text=None):
        """Status, Ablauffarbe, Buttons und Token-Info aus einem Zustand setzen."""
        if status_text is None:
            status_text = _idle_status(state, typed)
        self._set_status(status_text,
                         not running and status_text == EXPIRED_LOGIN_STATUS)
        self._apply_button_state(running, _logged_in(state, typed))
        self._update_token_info(state, typed)

    def _update_token_info(self, state=None, typed=False):
        """Ablauf des Refresh-Tokens und nächste Erneuerung anzeigen."""
        label = getattr(self, "token_info", None)
        if label is None:
            return
        if state is None:
            state = self._token_state()
        text = "" if typed else _token_info_text(state, time.time())
        label.setText(text)
        label.setStyleSheet("color: #b00020;" if text and state.expired else "")
        label.setVisible(bool(text))

    def _apply_button_state(self, running, logged_in):
        login_button = self.login_button
        if login_button is not None:
            login_button.setText(
                "Verbindung prüfen" if logged_in else LOGIN_BUTTON_TEXT)
            login_button.setToolTip(
                'Prüft die gespeicherte Anmeldung. Öffnet den Browser nur bei Bedarf.'
                if logged_in else LOGIN_BUTTON_TIP)
        if not running:
            _apply_busy(self, False)
        self.primary.setText("Abbrechen" if running else COMPARE_BUTTON_TEXT)
        self.primary.setEnabled(True if running else logged_in)
        self.primary.setToolTip(
            'Bereits übertragene Änderungen bleiben bestehen.' if running else
            COMPARE_BUTTON_TIP if logged_in else 'Noch nicht angemeldet. ' + RELOGIN)

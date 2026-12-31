"""Kontoauswahl und Kontobearbeitung des Sync-Dashboards."""
from qt.core import QInputDialog
from calibre.gui2 import error_dialog, info_dialog
from .config import (PREFERRED_FORMATS, account_state_key,
                     forget_book_state,
                     remove_account as remove_saved_account,
                     save_account, set_active_account, settings)
from .sync_results import mirror_account_reading, report
from .tolino import hardware_id, log_warning, sanitize_error
from .ui_dashboard_parts import _ask


class AccountActionsMixin:

    def _save_visible_account(self, values=None):
        if not self.account_name:
            return True
        values = dict(values or self.values())
        name = str(values.get("account_name") or "")
        if not name:
            # Fehlende Konten dürfen keinen fremden Zustand überschreiben.
            log_warning('Das sichtbare Konto existiert nicht mehr; Änderungen wurden nicht gespeichert.')
            return True
        # Ein unverändertes Feld darf eine vom Worker übernommene Geräte-ID
        # nicht mit einem veralteten Anzeigewert überschreiben.
        if not self._hardware_edited:
            values.pop("hardware_id", None)
        # ``False`` statt Ausnahme: der Speicher ist unlesbar oder das Konto
        # fehlt. Ein Aufrufer, der den Zustand braucht, muss abbrechen.
        if not save_account(name, values, active=name,
                            preferred_formats=values[PREFERRED_FORMATS]):
            return False
        self._hardware_edited = False
        return True

    def _save_failed(self, title):
        error_dialog(
            self, title,
            "Die Einstellungsdatei konnte nicht geschrieben werden. Die "
            "Eingaben bleiben stehen; bitte erneut versuchen.", show=True)

    def _save_settings(self):
        if self._save_visible_account():
            return True
        self._save_failed("Einstellungen nicht gespeichert")
        return False

    def _mark_hardware_edited(self, _text=""):
        self._hardware_edited = True

    def _account_selected(self, index, combo):
        if index < 0 or not self.account_names:
            return
        self.switch_account(combo.itemData(index))

    def _restore_account_choice(self):
        for widget in (getattr(self, "account_select", None),
                       getattr(self, "account_quick", None)):
            if widget is None:
                continue
            try:
                widget.blockSignals(True)
                widget.setCurrentIndex(max(0, widget.findData(self.account_name)))
            except Exception as exc:
                log_warning('Kontoauswahl konnte nicht zurückgesetzt werden: %s' % sanitize_error(exc))
            finally:
                try:
                    widget.blockSignals(False)
                except Exception:
                    pass

    def switch_account(self, name):
        """Konto wechseln – erst sichern, dann das neue laden.

        Ein Weg für beide Stellen (erste Seite und Einstellungen): das
        sichtbare Konto wird gespeichert, das gewählte wird das aktive, und
        `load_values` holt Buchhändler, Gerätekennung und Anmeldung dazu.
        Angezeigtes und aktives Konto sind danach IMMER dasselbe: sonst
        lesen settings() und die Konto-Zuordnung das vorherige Konto.
        """
        name = str(name or "")
        if not name or name == self.account_name:
            return False
        if name not in self.account_names:
            return False
        # Eine laufende Anmeldeprüfung bleibt an ihr Startkonto gebunden.
        login = self.login_thread
        if login is not None and login.isRunning():
            try:
                self.load_values()
            except Exception as exc:
                log_warning('Kontoansicht konnte nicht neu geladen werden: %s' % sanitize_error(exc))
                self._restore_account_choice()
            return False
        if not self._save_settings():
            # Ein nicht gesicherter Stand darf keinen Kontowechsel auslösen:
            # sonst überschreibt der nächste Schreibvorgang ihn endgültig.
            # Die Auswahl geht zurück; die Felder bleiben unangetastet.
            self._restore_account_choice()
            return False
        if not set_active_account(name):
            self._save_failed("Konto nicht gewechselt")
            self.load_values()
            return False
        self.load_values()
        # Ein bewusster Wechsel beendet den Rückfall eines neuen Kontos.
        self._account_before_new = ""
        return True

    def new_account(self):
        if not self._save_settings():
            return
        # Das bisherige Konto bleibt der Rückfall, falls das neue gleich
        # wieder entfernt wird: sonst landete man in einem fremden Konto
        # und wäre ohne eigenes Zutun abgemeldet.
        self._account_before_new = self.account_name
        base, accepted = QInputDialog.getText(self, "Neues Konto", "Name:")
        base = str(base).strip()
        if not accepted or not base:
            # Der Rückfall gehoert zu einem angelegten Konto, nicht zu
            # einem abgebrochenen Dialog.
            self._account_before_new = ""
            return
        names = set(self.account_names)
        name, number = base, 2
        while name in names:
            name = "%s-%d" % (base, number)
            number += 1
        if not save_account(name, {"name": name}, active=name):
            self._save_failed("Konto nicht angelegt")
            self._account_before_new = ""
            return
        self.load_values()
        # Der Rückfall bleibt bis zum Entfernen stehen: nur so landet ein
        # gerade angelegtes und sofort entferntes Konto wieder beim
        # bisherigen statt beim ersten Konto.
        self.account_select.setCurrentIndex(self.account_select.findData(name))

    def remove_account(self):
        if len(self.account_names) <= 1:
            # Stiller Rücklauf sähe wie ein kaputter Knopf aus: sagen, warum
            # das letzte Konto bleibt.
            info_dialog(
                self, "Konto bleibt",
                "Mindestens ein Konto muss bleiben. Lege zuerst ein weiteres "
                "Konto an, wenn du dieses entfernen willst.",
                show=True, show_copy_button=False)
            return
        name = self.account_name
        text = ("Konto «%s» entfernen? Anmeldung und Sync-Stand dieses Kontos "
                "werden gelöscht. Bücher in tolino und Calibre bleiben.")
        if not _ask(self, "Konto entfernen", text % name):
            return
        previous = str(getattr(self, "_account_before_new", "") or "")
        # Die Konto-ID vor dem Entfernen merken: danach ist sie nicht mehr
        # aufloesbar, der Stand in dieser Bibliothek bliebe sonst liegen.
        state_key = account_state_key(name)
        if not remove_saved_account(name):
            self._save_failed("Konto nicht entfernt")
            return
        database = getattr(getattr(self, "gui", None), "current_db", None)
        if database is not None and not forget_book_state(
                database, name, key=state_key):
            log_warning('Sync-Stand des Kontos konnte nicht aus der Bibliothek gelöscht werden.')
            report(self, 'fehler', 'Sync-Stand nicht gelöscht',
                   'Das Konto wurde entfernt, der Sync-Stand in dieser '
                   'Bibliothek aber nicht gelöscht. Bitte den Sync-Stand '
                   'prüfen und das Konto bei Bedarf erneut entfernen.',
                   'Konto entfernen')
        # `remove_account` wählt das erste verbliebene Konto. Wer nur ein
        # gerade angelegtes Konto verwirft, will aber in seinem bisherigen
        # Konto bleiben -- nicht in einem fremden, abgemeldeten.
        remaining = [item["name"] for item in settings()["accounts"]]
        if previous and previous != name and previous in remaining:
            set_active_account(previous)
        self._account_before_new = ""
        self.load_values()

    def load_values(self):
        values = settings()
        self.account_names = [item["name"] for item in values["accounts"]]
        self.account_name = values["active_account"]
        for combo in (self.account_select, self.account_quick):
            combo.blockSignals(True)
            combo.clear()
            for name in self.account_names:
                combo.addItem(name, name)
            combo.setCurrentIndex(max(0, combo.findData(self.account_name)))
            combo.blockSignals(False)
        # Ein einziges Konto braucht keine Auswahl auf der ersten Seite.
        multiple = len(self.account_names) > 1
        self.account_quick.setVisible(multiple)
        self.account_quick_label.setVisible(multiple)
        # Der Buchhändler ist reine Anzeige: gesetzt wird er beim Anmelden
        # aus dem Token; die Auswahl in den Einstellungen ist nur Rückfall.
        self.partner.blockSignals(True)
        self.partner.setCurrentIndex(max(0, self.partner.findData(values['partner_id'])))
        self.partner.blockSignals(False)
        self._partner_chosen = False
        self.hardware.setText(values["hardware_id"] or hardware_id())
        self._hardware_edited = False
        # Das leere Feld darf einen rotierten Token nicht überschreiben.
        self.refresh.setText("")
        self.formats.setText(", ".join(values["preferred_formats"]))
        self.update_status()
        self._refresh_columns_hint()
        mirror_account_reading(self, self.account_name)

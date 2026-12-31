"""Aufbau und Bestätigungen des Sync-Dashboards."""
from calibre.gui2 import error_dialog, info_dialog
from .config import columns_hint_pending, remember_columns_hint
from .identifiers import display_title
from .library import (COLUMN_KIND_NAMES, COLUMN_PURPOSES, CUSTOM_COLUMNS,
                      create_custom_columns, existing_custom_columns)
from .partners import PARTNERS
from .tolino import log_warning, sanitize_error
from qt.core import (QComboBox, QDialog, QFormLayout, QGroupBox,
                     QHBoxLayout, QLabel, QLineEdit, QMessageBox, QProgressBar,
                     QPushButton, QToolButton, QVBoxLayout, QWidget, Qt)
from .ui_common import (COMPARE_BUTTON_TEXT, COMPARE_BUTTON_TIP,
                        LOGIN_BUTTON_TEXT, LOGIN_BUTTON_TIP, divider, scale_font)


def _button(text, tip="", slot=None):
    button = QPushButton(text)
    if tip:
        button.setToolTip(tip)
    if slot is not None:
        button.clicked.connect(slot)
    return button


def _section_label(text):
    return scale_font(QLabel(text), bold=True)


def _combo(items=(), tip="", slot=None, activated=None):
    combo = QComboBox()
    for text, data in items:
        combo.addItem(text, data)
    if tip:
        combo.setToolTip(tip)
    if slot is not None:
        # Nur echte Indexwechsel; programmgesteuertes Laden blockt Signale.
        combo.currentIndexChanged.connect(slot)
    if activated is not None:
        # Auch die bewusste erneute Auswahl desselben Eintrags zaehlt.
        combo.activated.connect(activated)
    return combo


def _settings_dialog(dashboard):
    dialog = QDialog(dashboard)
    dialog.setWindowTitle("Einstellungen")
    dialog.setMinimumWidth(560)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(16, 14, 16, 12)
    layout.setSpacing(12)
    for name, title in (("transfer", "Übertragung"),
                        ("accounts", "Konten und Anmeldung")):
        group = QGroupBox(title)
        setattr(dialog, name, group)
        form = QFormLayout(group)
        form.setContentsMargins(12, 10, 12, 10)
        form.setSpacing(8)
        setattr(dialog, name + "_form", form)
        layout.addWidget(group)
    dialog.close_button = _button(
        "Speichern und schliessen",
        "Speichert die Änderungen und schliesst die Einstellungen.",
        dashboard.close_settings)
    row = QHBoxLayout()
    row.addStretch(1)
    row.addWidget(dialog.close_button)
    layout.addLayout(row)
    return dialog


def _ask(dialog, title, text):
    yes = QMessageBox.StandardButton.Yes
    no = QMessageBox.StandardButton.No
    return QMessageBox.question(dialog, title, text, yes | no, no) == yes


def confirm_deletions(dialog, removals, titles=None):
    """Ausdrücklich vorgemerkte tolino-Kopien vor dem Löschen bestätigen."""
    titles = titles if isinstance(titles, dict) else {}
    lines = []
    for _key, tolino_id in removals:
        title = display_title(titles.get(str(tolino_id)))
        lines.append("- %s" % title)
    if len(removals) == 1:
        text = '1 Buch wird aus tolino gelöscht (in Calibre bleibt es):\n\n%s' % '\n'.join(lines)
    else:
        text = '%d Bücher werden aus tolino gelöscht (in Calibre bleiben sie):\n\n%s' % (len(removals), '\n'.join(lines))
    return _ask(dialog, "Bücher aus tolino löschen?", text)


def confirm_replacements(dialog, jobs):
    """Ersetzen einer vorhandenen tolino-Kopie vorher ansprechen."""
    titles = ["- %s" % job.label() for job in jobs[:20]]
    count = len(jobs)
    if count == 1:
        text = ("Die tolino-Kopie dieses Buchs wird ersetzt. Lesestatus, "
                "Lesefortschritt und Sammlungen der alten Kopie gehen "
                "verloren:\n\n%s" % "\n".join(titles))
    else:
        text = ("Die tolino-Kopie dieser %d Bücher wird ersetzt. "
                "Lesestatus, Lesefortschritt und Sammlungen der alten "
                "Kopien gehen verloren:\n\n%s" % (count, "\n".join(titles)))
    if count > 20:
        text += "\n- … und %d weitere" % (count - 20)
    return _ask(dialog, "tolino-Kopie ersetzen?", text)


def report_skipped_uploads(dialog, skipped_uploads, nothing_else=False):
    """Bücher ohne verwendbare Datei melden; True heisst «nichts zu tun»."""
    text = 'Diese Bücher haben keine Datei im gewählten Format:\n\n%s' % '\n'.join(skipped_uploads)
    if not nothing_else:
        text += "\n\nDie übrigen Aktionen werden trotzdem ausgeführt."
    QMessageBox.warning(dialog, "Einige Bücher wurden nicht hochgeladen", text)
    return bool(nothing_else)


class DashboardParts:
    """Widget-Aufbau; Ablauf und Zustand bleiben im Dashboard."""

    def _build_ui(self):
        self.setMinimumWidth(520)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(10)
        self.heading = scale_font(QLabel("tolino Cloud Sync"), 1.3, bold=True)
        root.addWidget(self.heading)
        root.addSpacing(4)
        self._build_main_actions(root)
        self.settings_dialog = _settings_dialog(self)
        self._build_transfer_settings()
        self._build_account_settings()
        root.addStretch(1)
        root.addWidget(divider())
        bottom = QHBoxLayout()
        self.version_label = QLabel()
        self.version_label.setToolTip('Vergleicht die installierte Plugin-Version mit dem Stand auf GitHub (main).')
        scale_font(self.version_label, 0.8)
        bottom.addWidget(self.version_label)
        bottom.addStretch(1)
        close = _button("Schliessen", "Schliesst das Fenster.", self.close)
        close.setAutoDefault(False)
        bottom.addWidget(close)
        root.addLayout(bottom)

    def _build_main_actions(self, root):
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.account_quick = _combo(
            tip="Jedes Konto hat eine eigene Anmeldung und einen eigenen "
                "Sync-Stand.",
            slot=lambda index: self._account_selected(
                index, self.account_quick))
        self.account_quick_label = _section_label("Konto")
        account_row = QHBoxLayout()
        account_row.addWidget(self.account_quick_label)
        account_row.addWidget(self.account_quick, 1)
        root.addLayout(account_row)
        self.login_button = _button(LOGIN_BUTTON_TEXT, LOGIN_BUTTON_TIP, self.browser_login)
        self.login_button.setAutoDefault(False)
        login_row = QHBoxLayout()
        login_row.addWidget(self.status, 1)
        login_row.addWidget(self.login_button)
        root.addWidget(_section_label("Anmeldung"))
        root.addLayout(login_row)
        self.token_info = QLabel()
        self.token_info.setWordWrap(True)
        scale_font(self.token_info, 0.9)
        self.token_info.setToolTip(
            "Der Ablauf steht im Refresh-Token. Die nächste Erneuerung "
            "plant der Keep-alive, solange Calibre läuft; ohne geöffnetes "
            "Calibre erneuert tools/token_refresh.py den Zugang, wenn es "
            "als geplanter Lauf eingerichtet ist.")
        self.token_info.setVisible(False)
        root.addWidget(self.token_info)
        self.primary = _button(COMPARE_BUTTON_TEXT, COMPARE_BUTTON_TIP, self.primary_action)
        self.primary.setMinimumHeight(42)
        self.primary.setDefault(True)
        scale_font(self.primary, 1.15, bold=True)
        self.settings_button = _button(
            'Einstellungen …', 'Dateiformate, Konten und Anmeldung.', self.open_settings)
        self.settings_button.setAutoDefault(False)
        self.progress_label, self.progress = QLabel("Bereit"), QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setVisible(False)
        self.progress_label.setVisible(False)
        self.progress_label.setWordWrap(True)
        root.addSpacing(4)
        root.addWidget(self.primary)
        root.addWidget(self.settings_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.columns_hint = QWidget()
        hint_row = QHBoxLayout(self.columns_hint)
        hint_row.setContentsMargins(0, 0, 0, 0)
        hint_label = QLabel(
            "Calibre-Spalten sind optional. In den Einstellungen lassen "
            "sie sich einzeln anlegen und erklären ihren Zweck.")
        hint_label.setWordWrap(True)
        hint_row.addWidget(hint_label, 1)
        dismiss = _button(
            "Verstanden", "Blendet diesen Hinweis dauerhaft aus.",
            self.dismiss_columns_hint)
        dismiss.setAutoDefault(False)
        hint_row.addWidget(dismiss)
        self.columns_hint.setVisible(False)
        root.addWidget(self.columns_hint)
        root.addWidget(self.progress_label)
        root.addWidget(self.progress)

    def _refresh_columns_hint(self):
        """Einmaligen Spaltenhinweis nur beim ersten Start zeigen."""
        try:
            visible = columns_hint_pending()
        except Exception as exc:
            log_warning("Hinweis zu Calibre-Spalten konnte nicht geladen "
                        "werden: %s" % sanitize_error(exc))
            visible = False
        self.columns_hint.setVisible(bool(visible))

    def dismiss_columns_hint(self):
        self.columns_hint.setVisible(False)
        if not remember_columns_hint():
            log_warning("Hinweis zu Calibre-Spalten konnte nicht gespeichert "
                        "werden.")

    def _build_transfer_settings(self):
        form = self.settings_dialog.transfer_form
        self.formats = QLineEdit()
        self.formats.setToolTip('EPUB oder PDF, durch Komma getrennt. Hochgeladen wird das erste vorhandene Format.')
        form.addRow("Dateiformate", self.formats)
        form.addRow(_section_label("Calibre-Spalten (optional)"))
        self.column_buttons = {}
        self.column_status = {}
        for label, _name, datatype in CUSTOM_COLUMNS:
            status = QLabel("vorhanden")
            button = _button(
                "#%s anlegen …" % label,
                "Legt die Spalte #%s (%s) an."
                % (label, COLUMN_KIND_NAMES.get(datatype, datatype)),
                lambda _checked=False, key=label: self.create_columns(key))
            action = QHBoxLayout()
            action.setContentsMargins(0, 0, 0, 0)
            action.addWidget(status)
            action.addWidget(button)
            action.addStretch(1)
            form.addRow("#%s" % label, action)
            purpose = QLabel(COLUMN_PURPOSES.get(label, ""))
            purpose.setWordWrap(True)
            form.addRow("", purpose)
            self.column_status[label] = status
            self.column_buttons[label] = button
        self._refresh_column_rows()

    def _build_account_settings(self):
        form = self.settings_dialog.accounts_form
        self.account_select = _combo(slot=lambda index: self._account_selected(index, self.account_select))
        self.account_new = _button("Konto hinzufügen", slot=self.new_account)
        self.account_remove = _button('Konto entfernen …', slot=self.remove_account)
        self.hardware = QLineEdit()
        self.hardware.setToolTip("Wird automatisch erzeugt und nur bei Bedarf geändert.")
        self.refresh = QLineEdit()
        self.refresh.setEchoMode(QLineEdit.EchoMode.Password)
        self.refresh.setPlaceholderText('Gespeichert – nur bei Bedarf ersetzen')
        self.refresh.setToolTip("Nur nötig, wenn die Anmeldung nicht funktioniert.")
        self.logout_button = _button('Abmelden', 'Löscht den gespeicherten Zugang dieses Kontos.', self.logout)
        self.partner = _combo(
            [(PARTNERS[pid]["name"], pid) for pid in sorted(PARTNERS)],
            "Nur nötig, wenn ein Zugang keinen Buchhändler nennt – sonst "
            "wird er beim Anmelden aus dem Token gelesen.",
            slot=self._partner_selected, activated=self._partner_selected)
        for label, widget in (
                ("Aktives Konto", self.account_select), ("", self.account_new)):
            form.addRow(label, widget)
        form.addRow(divider())
        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText("Erweiterte Angaben")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setChecked(False)
        self.advanced_toggle.setAutoRaise(True)
        self.advanced_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.advanced_toggle.setArrowType(Qt.ArrowType.RightArrow)
        scale_font(self.advanced_toggle, bold=True)
        self.advanced_toggle.toggled.connect(self._toggle_advanced_fields)
        form.addRow(self.advanced_toggle)
        self._advanced_fields = []
        for label_text, widget in (
                ("Buchhändler", self.partner),
                ("Gerätekennung", self.hardware),
                ("Zugangstoken", self.refresh)):
            label = QLabel(label_text)
            form.addRow(label, widget)
            self._advanced_fields.extend((label, widget))
        self._toggle_advanced_fields(False)
        form.addRow(divider())
        form.addRow("", self.logout_button)
        form.addRow("", self.account_remove)

    def _toggle_advanced_fields(self, visible):
        visible = bool(visible)
        for widget in getattr(self, "_advanced_fields", ()):
            widget.setVisible(visible)
        toggle = getattr(self, "advanced_toggle", None)
        if toggle is not None:
            toggle.setArrowType(
                Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow)
            toggle.setToolTip(
                "Buchhändler, Gerätekennung und Zugangstoken ausblenden."
                if visible else
                "Buchhändler, Gerätekennung und Zugangstoken anzeigen.")
        dialog = getattr(self, "settings_dialog", None)
        if dialog is not None and dialog.isVisible():
            dialog.adjustSize()

    def _refresh_column_rows(self):
        """Vorhandene Spalten als «vorhanden» zeigen, fehlende mit Knopf."""
        database = getattr(self.gui, "current_db", None)
        try:
            existing = existing_custom_columns(database)
        except Exception as exc:
            log_warning("Calibre-Spalten konnten nicht geprüft werden: %s"
                        % sanitize_error(exc))
            existing = set()
        for label, button in self.column_buttons.items():
            present = label in existing
            self.column_status[label].setVisible(present)
            button.setVisible(not present)

    def create_columns(self, label):
        database = getattr(self.gui, "current_db", None)
        try:
            created = create_custom_columns(database, (label,))
        except Exception as exc:
            log_warning("Spalte #%s konnte nicht angelegt werden: %s"
                        % (label, sanitize_error(exc)))
            error_dialog(self, "Spalte nicht angelegt", str(exc), show=True)
            return
        self._refresh_column_rows()
        if not created:
            info_dialog(self, "Calibre-Spalte",
                        "Die Spalte #%s ist schon vorhanden." % label,
                        show=True, show_copy_button=False)
            return
        info_dialog(
            self, "Calibre-Spalte angelegt",
            "Angelegt: #%s. Calibre neu starten, damit die Spalte in der "
            "Bibliothek nutzbar ist." % label,
            show=True, show_copy_button=False)

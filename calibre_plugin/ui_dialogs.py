"""Dialoge für den tolino-Bibliotheksvergleich."""
import os
import re
from collections import namedtuple
from typing import NamedTuple

from qt.core import (QCheckBox, QComboBox, QDialog, QEvent, QFileDialog, QGridLayout, QTimer,
                     QHBoxLayout, QHeaderView, QItemSelectionModel, QLabel,
                     QMenu, QMessageBox, QPushButton, QScrollArea, QStyle, QStyledItemDelegate,
                     QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget, Qt)
from .ui_common import (OPEN_POINTS_TEXT, SYNC_BUTTON_TEXT, _set_enabled,
                        divider, gui_guard, scale_font, start_call)
from .planning import plural
from calibre.gui2 import error_dialog, info_dialog
from .comparison import comparison_sort_key
from .identifiers import valid_book_uuid
from .library import TOLINO_IGNORE_COLUMN
from .matching import canonical_isbn, normalize_match_text, normalize_title
from .tolino import log_info, log_warning, report_error, sanitize_error


def _selected_rows(table):
    return [index.row() for index in table.selectionModel().selectedRows()]


def _by_fields(*fields, fold=()):
    return lambda row: tuple((str(row.get(f) or '').casefold() if f in fold else str(row.get(f) or '') for f in fields))


_by_title = _by_fields("title", "authors", fold=("title", "authors"))
_by_authors = _by_fields("authors", "title", fold=("authors", "title"))


_by_hint = _by_fields("explanation", "title", fold=("title",))
_by_isbn = _by_fields("isbn", "title", fold=("title",))
_by_tolino_id = _by_fields("tolino_id", "title", fold=("title",))
_by_uuid = _by_fields("uuid", "title", fold=("title",))


def _by_presence(is_present):
    return lambda row: (0 if is_present(row) else 1,) + _by_title(row)


_by_calibre = _by_presence(lambda row: row.get("book_id") is not None)
_by_cloud = _by_presence(lambda row: bool(row.get("tolino_id")))


def _metadata_first(row):
    return (0 if row.get('metadata') else 1,) + comparison_sort_key(row)[2:]


def row_choice(row, key):
    """Aktuelle Auswahl einer Vergleichszeile; «read» liegt im ReadState."""
    if key == "read": return bool(getattr(row.get("read"), "chosen", False))
    return bool(row.get(key))


_read_first = _by_presence(lambda row: row_choice(row, "read"))


def _by_progress(row):
    progress = row.get("progress")
    percent = getattr(progress, 'percent', None) if getattr(progress, 'known', False) else None
    return (0 if percent is not None else 1,) + (-int(percent) if percent is not None else 0,) + _by_title(row)


class _Column(NamedTuple):
    """Eine Vergleichsspalte: Titel, Tooltip, Sortierschlüssel, technisch."""

    label: str
    tooltip: str
    sort_key: object
    technical: bool = False


_READ_COLUMN_TOOLTIP = ("Auswahl = gelesen; keine Auswahl = ungelesen. Die "
                        "Calibre-Spalte #tolino_read ist nur informativ.")
_EMPTY_PREFIX = "Es wurde nichts geändert: Die markierten Bücher "
_IS_DELETED = lambda row: bool(row.get("delete_cloud"))
_CAN_DELETE = lambda row: not _IS_DELETED(row) and row_capabilities(row)["delete"]
_DELETE_CLOUD = "delete_marked_from_cloud"
_CLEAR_CLOUD = "clear_cloud_delete_for_marked_rows"
_CloudDelete = namedtuple("_CloudDelete", "label title message predicate action")
_CLOUD_DELETE_SPECS = {
    _DELETE_CLOUD: _CloudDelete(
        "Aus der tolino Cloud löschen …", "Nichts zu löschen",
        _EMPTY_PREFIX + "liegen nicht in tolino oder sind bereits zum Löschen markiert.",
        _CAN_DELETE, lambda row: row.update(delete_cloud=True, upload=False, metadata=False)),
    _CLEAR_CLOUD: _CloudDelete(
        "Löschmarkierung aufheben", "Löschmarkierung aufheben",
        _EMPTY_PREFIX + "sind nicht zum Löschen vorgemerkt.",
        _IS_DELETED, lambda row: row.pop('delete_cloud', None)),
}


_COPY_ACTIONS_HINT = ("Herunterladen speichert die Kopie. Löschen vormerken wirkt erst "
                      "mit «Änderungen synchronisieren».")


def _download_name(row):
    title = str(row.get("title") or "tolino-book")
    title = re.sub(r'[\\/:*?"<>|]', "_", title).strip(" .") or "tolino-book"
    return title + ".epub"


def _start_copy_download(owner, row, get_client, on_done, on_failed, set_busy):
    """Gemeinsamer Download-Weg für Vergleichsfenster und «Offene Punkte klären»."""
    tolino_id = str(row.get("tolino_id") or "").strip()
    if not tolino_id:
        QMessageBox.information(owner, "Buch nicht in tolino vorhanden",
              "Dieses Buch kann nicht aus tolino heruntergeladen werden, "
              "weil es im ausgewählten Konto nicht vorhanden ist.")
        return False
    path, _ = QFileDialog.getSaveFileName(
        owner, 'Buch speichern', _download_name(row),
        'EPUB (*.epub);;PDF (*.pdf)')
    if not path: return False
    owner._download_path = path
    if getattr(owner, "_call_thread", None) is not None: return False
    set_busy(True, "Buchdatei wird aus tolino geladen …")
    start_call(owner, lambda: get_client().download(tolino_id), on_done, on_failed)
    return True


def _write_download(owner, path, result):
    data = bytes(result or b"")
    # Dateiendung an den gelieferten Inhalt anpassen (EPUB/PDF).
    target = str(path)
    if target.casefold().endswith(".epub") and data[:4] == b"%PDF":
        target = target[:-5] + ".pdf"
    if target.casefold().endswith(".pdf") and data[:4] == b"PK\x03\x04":
        target = target[:-4] + ".epub"
    if target != path:
        # Im Sandbox-Portal ist nur der im Dateidialog freigegebene Pfad
        # schreibbar. Ein nachtraegliches Umbenennen schriebe daneben und
        # meldete trotzdem Erfolg: hier den richtigen Namen bestaetigen
        # lassen, damit die Datei wirklich dort landet.
        target, _ = QFileDialog.getSaveFileName(
            owner, 'Buch speichern', target,
            'EPUB (*.epub);;PDF (*.pdf)')
        if not target:
            info_dialog(owner, 'Nicht gespeichert',
                        'Es wurde nichts gespeichert.',
                        show=True, show_copy_button=False)
            return
    # Der Dateidialog fragt bei einer vorhandenen Datei selbst nach dem
    # Überschreiben; eine zweite Rückfrage wäre nur ein doppelter Dialog.
    try:
        with open(target, "wb") as handle:
            handle.write(data)
    except OSError as exc:
        # Der rohe Errno-Text ist englisch; im Fenster steht der Grund
        # auf Deutsch, die technische Ursache bleibt im Calibre-Log.
        log_warning("Speichern nach %r fehlgeschlagen: %s"
                    % (target, sanitize_error(exc)))
        message = ("Der Speicherort ist nicht beschreibbar. Bitte einen "
                   "anderen Ordner wählen.")
        error_dialog(owner, "Speichern fehlgeschlagen", message, show=True)
        return
    info_dialog(owner, 'Buch gespeichert', 'Gespeichert unter: %s' % target, show=True, show_copy_button=False)


class _ActionSpec(NamedTuple):
    """Eine Auswahlspalte: Schlüssel, Titel, Tooltip, Sortierung, Texte."""

    key: str
    label: str
    tooltip: str
    sort_key: object
    feedback: tuple


# EINE Quelle fuer Spalten, Auswahlschluessel und Rueckmeldungstexte.
_ACTION_SPECS = (
    _ActionSpec("upload", "Upload", "Buchdatei in die Cloud hochladen.",
                comparison_sort_key,
                ("Upload aktiviert", "Upload deaktiviert")),
    _ActionSpec("metadata", "Buchangaben",
                "Titel, Autor und ISBN ohne Upload aktualisieren.",
                _metadata_first,
                ("Buchangaben aktiviert", "Buchangaben deaktiviert")),
    _ActionSpec("read", "Gelesen", _READ_COLUMN_TOOLTIP, _read_first,
                ("Als gelesen markiert", "Als ungelesen markiert")),
)


def row_capabilities(row):
    """Was darf diese Vergleichszeile? -- EINE Quelle für alle vier Stellen.

    Die Funktion beschreibt nur die technische Anwendbarkeit, nicht die
    Empfehlung: ein unsicher zugeordnetes Buch darf manuell hochgeladen
    werden, wird aber nicht vorgeschlagen. Export und Löschmarkierung sind
    keine Auswahlspalten und deshalb hier nicht enthalten.
    """
    has_book = row.get("book_id") is not None
    in_cloud = bool(row.get("tolino_id"))
    ignored = bool(row.get("ignored"))
    deleting = _IS_DELETED(row)
    usable = not ignored and not deleting
    return {
        "upload": bool(has_book and usable
                       and row.get("has_preferred_format", True)),
        "metadata": bool(has_book and in_cloud and usable),
        "read": bool(in_cloud and usable and row["read"].known),
        # Download ist auch für eine bereits markierte Kopie sinnvoll:
        # damit lässt sich die Datei vor dem Löschen noch retten.
        "download": in_cloud,
        "delete": bool(in_cloud and not ignored),
        "usable": usable,
    }


class _CellCheckDelegate(QStyledItemDelegate):
    """Schaltet eine Auswahlzelle beim Klick auf die ganze Zelle um.

    Gezeichnet wird der normale, linksbündige Qt-Indikator; ein eigener
    Paint-Pfad ist weder nötig noch erwünscht.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last_toggle, self._ignore_release = None, False

    def editorEvent(self, event, model, option, index):
        if event.type() == QEvent.Type.MouseButtonPress:
            self._last_toggle, self._ignore_release = None, False
            return False
        if event.type() == QEvent.Type.MouseButtonDblClick:
            if (self._last_toggle is not None
                    and self._last_toggle[:2] == (model, index)):
                model.setData(self._last_toggle[1], self._last_toggle[2], Qt.ItemDataRole.CheckStateRole)
            self._last_toggle, self._ignore_release = None, True
            return True
        if (event.type() == QEvent.Type.MouseButtonRelease
                and self._ignore_release):
            self._ignore_release = False
            return True
        if event.type() != QEvent.Type.MouseButtonRelease:
            return QStyledItemDelegate.editorEvent(self, event, model, option, index)
        if event.button() != Qt.MouseButton.LeftButton: return False
        flags = model.flags(index)
        required = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
        if (flags & required) != required: return False
        state = index.data(Qt.ItemDataRole.CheckStateRole)
        previous = state
        checked = getattr(state, 'value', state) == Qt.CheckState.Checked.value
        state = (Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)
        changed = model.setData(index, state, Qt.ItemDataRole.CheckStateRole)
        if changed:
            self._last_toggle = (model, index, previous)
        return changed


class InventoryDialog(QDialog):
    """Bestandsvergleich: pro Buch drei Aktionen zum Auswählen.

    Links stehen **Upload** (Datei), **Buchangaben** (Titel, Autor und ISBN)
    oder **Lesestatus**. Die Spalten **Calibre** und **tolino** zeigen
    den Bestand; **Hinweis** erklärt die Zeile. Technische Angaben und
    Sammelaktionen sind getrennt erreichbar.
    """

    ACTION_KEYS = tuple(spec.key for spec in _ACTION_SPECS)
    ACTION_COLUMNS = tuple((_Column(spec.label, spec.tooltip, spec.sort_key) for spec in _ACTION_SPECS))
    ACTION_LABELS = {
        (spec.key, enabled): spec.feedback[0 if enabled else 1]
        for spec in _ACTION_SPECS for enabled in (True, False)
    }
    ACTION_TOOLTIPS = {spec.key: spec.tooltip for spec in _ACTION_SPECS}
    ACTION_TOOLTIPS['read'] = _READ_COLUMN_TOOLTIP + ' Im ausgewählten tolino-Konto änderbar.'
    DATA_COLUMNS = (
        _Column("Calibre", "Buch in Calibre vorhanden.", _by_calibre),
        _Column("tolino",
                "Buch im ausgewählten tolino-Konto vorhanden.", _by_cloud),
        _Column("Buchtitel", "Buchtitel", _by_title),
        _Column("Autor(en)", "Autor(en)", _by_authors),
        _Column("Hinweis", "Grund und Unterschiede des Vergleichs.",
                _by_hint),
        _Column("Fortschritt",
                "Lesefortschritt aus tolino (nur Anzeige, kein "
                "Rückschreiben).", _by_progress),
        _Column("ISBN", "ISBN (technisch, ausgeblendet)", _by_isbn, True),
        _Column("tolino-ID",
                "tolino-ID der Cloud-Kopie (technisch, ausgeblendet)",
                _by_tolino_id, True),
        _Column("UUID",
                "Calibre-UUID (technisch, ausgeblendet)", _by_uuid, True),
    )
    COLUMNS = ACTION_COLUMNS + DATA_COLUMNS
    HEADERS = tuple(column.label for column in COLUMNS)
    TECHNICAL_COLUMNS = tuple((index for index, column in enumerate(COLUMNS) if column.technical))
    TITLE_COLUMN = HEADERS.index("Buchtitel")
    AUTHORS_COLUMN = HEADERS.index("Autor(en)")
    HINT_COLUMN = HEADERS.index("Hinweis")
    GROUP_FILTERS = (
        ("Alle", None),
        ("Aktion nötig", "action"),
        ("Nur in tolino", "tolino_only"),
        ("Zu prüfen", "review"),
        ("Unverändert", "unchanged"),
        ("Ignoriert", "ignored"),
    )

    IGNORED_TOOLTIP = 'In Calibre ignoriert (%s) – wird nicht abgeglichen.' % TOLINO_IGNORE_COLUMN
    DELETE_TOOLTIP = 'Zum Löschen aus tolino markiert – zuerst «Löschmarkierung aufheben».'
    TITLE_TEXT = "Calibre mit tolino vergleichen"
    INTRO_TIP = ("Wähle pro Buch: Upload (Buchdatei), Buchangaben "
                 "(Titel, Autor, ISBN) oder Lesestatus. Unklare Fälle "
                 "klärst du unter «Offene Punkte klären». Übertragen wird "
                 "erst mit «Änderungen synchronisieren».")

    # (Label, Methode, feste Argumente, Prädikat): EINE Tabelle für Menü,
    # Sichtbarkeit und Ausführung.
    ROW_ACTIONS = (
        ("Upload aktivieren", "set_column_for_marked_rows",
         ("upload", True, "haben schon diese Auswahl oder keine Datei"),
         lambda row: (row_capabilities(row)["upload"]
                      and not row.get("upload"))),
        ("Upload deaktivieren", "set_column_for_marked_rows",
         ("upload", False, "waren schon abgewählt oder haben keine Datei"),
         lambda row: bool(row.get("upload"))),
        ("Buchangaben aktivieren", "set_column_for_marked_rows",
         ("metadata", True,
          "haben schon diese Auswahl oder liegen nicht in der Cloud"),
         lambda row: (row_capabilities(row)["metadata"]
                      and not row.get("metadata"))),
        ("Buchangaben deaktivieren", "set_column_for_marked_rows",
         ("metadata", False,
          "waren schon abgewählt oder liegen nicht in der Cloud"),
         lambda row: bool(row.get("metadata"))),
        ("Als gelesen markieren", "set_column_for_marked_rows",
         ("read", True,
          "sind schon gelesen oder liegen nicht in der Cloud"),
         lambda row: (row_capabilities(row)["read"]
                      and not row_choice(row, "read"))),
        ("Als ungelesen markieren", "set_column_for_marked_rows",
         ("read", False,
          "sind bereits ungelesen oder liegen nicht in der Cloud"),
         lambda row: (row_capabilities(row)["read"]
                      and row_choice(row, "read"))),
        ("Aus tolino herunterladen …", "download_selected", (),
         lambda row: row_capabilities(row)["download"]),
    ) + tuple((spec.label, method, (), spec.predicate)
              for method, spec in _CLOUD_DELETE_SPECS.items())

    @staticmethod
    def default_actions(row):
        """Vorschläge für Upload und Buchangaben dieser Zeile.

        Unsichere Zuordnungen bleiben unverändert, da ein Upload Duplikate
        erzeugen könnte. Bücher ohne passendes Upload-Format erhalten keinen
        Upload-Vorschlag.
        """
        caps = row_capabilities(row)
        if not caps["usable"] or row.get("status") == "review": return (False, False)
        if row.get("book_id") is None or not row.get("tolino_id"):
            if row.get("stale_cloud_id"): return (False, False)
            return (caps["upload"], False)
        if row.get("status") == "changed":
            if row.get("file_changed"): return (caps["upload"], False)
            return (False, caps["metadata"])
        return (False, False)

    def __init__(self, rows, parent=None, client_factory=None, options=None,
                 on_pair=None, on_ignore=None):
        QDialog.__init__(self, parent)
        self.setWindowTitle(self.TITLE_TEXT)
        self.client_factory = client_factory
        self.on_pair = on_pair
        self.on_ignore = on_ignore
        # Eine Anmeldung fuer das ganze Fenster: jede Aktion loggte sonst neu
        # ein und rotierte dabei den Refresh-Token.
        self._cached_client, self._technical_visible = None, False
        self.options = dict(options or {})
        self._syncing_checks, self._call_thread = False, None
        self.rows = []
        # Der Tabellenaufbau aktualisiert die Zusammenfassung vor dem Footer.
        self.summary = self.confirm = self.action_feedback = None
        self._prepare_rows(rows)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setMinimumSize(640, 460)
        self.resize(960, 560)
        layout = QVBoxLayout(self)
        self._build_header(layout)
        self._build_toolbar(layout)
        self._build_table(layout)
        self._build_footer(layout)

    def _prepare_rows(self, rows):
        for row in rows:
            row = dict(row)
            if "candidate_ids" in row:
                row["candidate_ids"] = list(row.get("candidate_ids") or ())
            if "upload" not in row or "metadata" not in row:
                row["upload"], row["metadata"] = self.default_actions(row)
            # Die Calibre-Spalte wird nur angezeigt. Die Auswahl folgt dem
            # Lesestatus des aktuell ausgewählten Tolino-Kontos.
            self.rows.append(row)
        self.rows = sorted(self.rows, key=comparison_sort_key)

    def _build_header(self, layout):
        heading = QLabel(self.TITLE_TEXT)
        heading.setToolTip(self.INTRO_TIP)
        scale_font(heading, 1.25, bold=True)
        layout.addWidget(heading)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        count = int(self.options.get("automatic") or 0)
        note = ("Serien werden als Sammlungen in tolino übernommen (%d offen)." % count
                if count else "")
        if not note and any(not row["read"].known for row in self.rows):
            note = 'Lesestatus unbekannt: konnte nicht geladen werden und wird nicht verändert.'
        if not note and self.options.get("ignore_column") is False:
            note = ("Spalte %s (Ja/Nein) anlegen: so markierte Bücher werden "
                    "nicht hochgeladen." % TOLINO_IGNORE_COLUMN)
        self.note = QLabel(note)
        self.note.setWordWrap(True)
        self.note.setVisible(bool(note))
        layout.addWidget(self.note)

    def _build_toolbar(self, layout):
        self.group_filter = QComboBox()
        for label, key in self.GROUP_FILTERS:
            self.group_filter.addItem(label, key)
        self.group_filter.setToolTip('Filtert nach Aktion, Cloud-Bestand, Prüfung oder unverändert.')
        self.group_filter.currentIndexChanged.connect(self._apply_group_filter)
        self.recommend = QPushButton("Vorschläge übernehmen")
        self.recommend.setToolTip('Wählt Upload oder Buchangaben für eindeutig zugeordnete Bücher.')
        self.recommend.setFlat(True)
        self.clear_selection = QPushButton("Auswahl aufheben")
        self.clear_selection.setToolTip('Setzt alle Auswahlen zurück. Nichts wird verändert.')
        self.clear_selection.setFlat(True)
        self.solve_button = QPushButton(OPEN_POINTS_TEXT)
        self.solve_button.setToolTip('Zeigt offene Fälle: Bücher zuordnen, Buchangaben oder Buchdateien prüfen, doppelte oder weitere tolino-Kopien.')
        self.row_actions = QPushButton("Aktionen für markierte Bücher …")
        self.row_actions.setToolTip('Zeilen mit Strg-/Shift-Klick markieren; alle mit Strg+A.')
        tools = QHBoxLayout()
        tools.addWidget(self.group_filter)
        tools.addWidget(self.row_actions)
        tools.addStretch(1)
        tools.addWidget(self.solve_button)
        layout.addLayout(tools)
        more = QHBoxLayout()
        more.addWidget(self.recommend)
        more.addWidget(self.clear_selection)
        more.addStretch(1)
        layout.addLayout(more)

    def _build_table(self, layout):
        self.table = QTableWidget(0, len(self.HEADERS))
        self._check_delegate = _CellCheckDelegate(self.table)
        for column in range(len(self.ACTION_COLUMNS)):
            self.table.setItemDelegateForColumn(column, self._check_delegate)
        self.table.setHorizontalHeaderLabels(self.HEADERS)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        for index, column in enumerate(self.COLUMNS):
            self.table.horizontalHeaderItem(index).setToolTip(column.tooltip)
        # Spaltenkopf-Klick sortiert; QTableWidget-eigenes Sortieren zoege die
        # Check-Zellen nicht mit -- deshalb baut _rebuild_table neu auf.
        self._sort_column = 0
        self._sort_descending = False
        table_header = self.table.horizontalHeader()
        scale_font(table_header, bold=True)
        table_header.setSortIndicatorShown(True)
        table_header.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        table_header.sectionClicked.connect(self._sort_by_column)
        self.table.itemChanged.connect(self._item_changed)
        self._rebuild_table(self.rows, resize_columns=True)
        layout.addWidget(self.table, 1)

    def _build_footer(self, layout):
        self.action_feedback = QLabel()
        self.action_feedback.setWordWrap(True)
        self.action_feedback.setVisible(False)
        layout.addWidget(self.action_feedback)
        self.technical_toggle = QCheckBox('Technische Details anzeigen (ISBN, tolino-ID, UUID)')
        self.technical_toggle.setToolTip("Zeigt ISBN, tolino-ID und UUID.")
        self.technical_toggle.toggled.connect(self._toggle_technical_columns)
        layout.addWidget(self.technical_toggle)
        self._apply_technical_visibility()
        buttons = QHBoxLayout()
        self.confirm = QPushButton(SYNC_BUTTON_TEXT)
        self.confirm.setToolTip("Überträgt die ausgewählten Änderungen.")
        scale_font(self.confirm, bold=True)
        cancel = QPushButton("Abbrechen")
        cancel.setToolTip(
            "Schliesst das Vergleichsfenster, ohne die vorgemerkten Änderungen zu übertragen. "
            "Bereits gespeicherte Zuordnungen bleiben gespeichert.")
        self.confirm.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.confirm)
        buttons.addStretch(1)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)
        self.recommend.clicked.connect(self.apply_recommended)
        self.clear_selection.clicked.connect(self.clear_all_selection)
        self.row_actions.clicked.connect(self.choose_row_action)
        self.solve_button.clicked.connect(self.solve_uncertain)
        self._update_summary()

    def _set_feedback(self, text):
        self.action_feedback.setText(text)
        self.action_feedback.setVisible(bool(text))

    def _toggle_technical_columns(self, visible):
        self._technical_visible = bool(visible)
        self._apply_technical_visibility()

    def _apply_technical_visibility(self):
        for column in self.TECHNICAL_COLUMNS:
            self.table.setColumnHidden(column, not self._technical_visible)

    def _choice_changed(self, row_index, column):
        row = self.rows[row_index]
        key = self.ACTION_KEYS[column]
        checked = self.table.item(row_index, column).checkState() == Qt.CheckState.Checked
        if key == "read":
            row["read"].chosen = checked
        else:
            row[key] = checked
        self._update_summary()

    def _set_check_quietly(self, row_index, column, value):
        previous = self._syncing_checks
        self._syncing_checks = True
        try:
            self.table.item(row_index, column).setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)
        finally:
            self._syncing_checks = previous

    def _item_changed(self, item):
        if self._syncing_checks: return
        column = item.column()
        if column in range(len(self.ACTION_COLUMNS)):
            self._choice_changed(item.row(), column)

    def solve_uncertain(self):
        """Dialog «Offene Punkte klären» öffnen und die Tabelle aktualisieren."""
        self._fill_remaining_rows()
        dialog = ProblemDialog(self.rows, on_pair=self.on_pair, parent=self,
                               on_ignore=self.on_ignore)
        feedback = ""
        try:
            dialog.exec()
            feedback = dialog.feedback.text()
        finally:
            dialog.deleteLater()
        self._rebuild_table(self.rows)
        if feedback:
            self._set_feedback(feedback)

    def clear_all_selection(self):
        """Auswahl und Löschmarkierungen in einem Schritt zurücksetzen."""
        for row in self.rows:
            _CLOUD_DELETE_SPECS[_CLEAR_CLOUD].action(row)
            row["upload"] = row["metadata"] = False
            state = row["read"]
            state.chosen = state.cloud
        self._rebuild_table(self.rows)

    def apply_recommended(self):
        """Die vorgeschlagenen Aktionen für alle Zeilen auswählen.

        Zeilen und Zellen bleiben synchron. Der Lesestatus bleibt bei
        Empfehlungen unverändert; zum Löschen markierte Zeilen unberührt.
        """
        for index, row in enumerate(self.rows):
            caps = row_capabilities(row)
            if not caps["usable"]: continue
            wanted = tuple(self.default_actions(row))
            for key, wanted_value in zip(self.ACTION_KEYS[:2], wanted):
                self._set_row_choice(index, key, bool(wanted_value) and caps[key], caps)
        self._update_summary()

    def automatic_actions_enabled(self):
        """Tun Automatiken ohne Auswahl WIRKLICH etwas?

        Eine eingeschaltete Option ist noch keine Aktion: nur der explizite
        Plan-Zähler beschreibt offene Sammlungszuordnungen. Fehlt er, wird
        keine unbelegte automatische Arbeit angenommen.
        """
        try:
            return int(self.options.get("automatic") or 0) > 0
        except (TypeError, ValueError):
            return False

    def selected_cloud_deletions(self):
        """(UUID, tolino-ID, Titel) der zum Löschen markierten Cloud-Kopien."""
        return [(str(row.get("uuid") or ""), str(row["tolino_id"]),
                 str(row.get("title") or ""))
                for row in self.rows
                if _IS_DELETED(row) and row_capabilities(row)["delete"]]

    def _selected_book_ids(self, key):
        return {row['book_id'] for row in self.rows if row.get(key) and row_capabilities(row).get(key)}

    def selected_read_changes(self):
        """(tolino-ID, Calibre-Nr., gelesen?, UUID) der offenen Änderungen.

        Die Zeile kennt Cloud-Stand und Auswahl; übertragen wird nur die
        Abweichung. Calibre-Nummer und UUID wandern mit, damit der bestätigte
        Stand im richtigen Konto-State landet und in die Spalte #tolino_read
        gespiegelt werden kann.
        """
        changes = []
        for row in self.rows:
            state = row["read"]
            if not row_capabilities(row)["read"] or not state.changed: continue
            changes.append((str(row['tolino_id']), row.get('book_id'), state.chosen, str(row.get('uuid') or '')))
        return changes

    def _marked_rows(self, empty_title=None, empty_text=None, predicate=None):
        marked = _selected_rows(self.table)
        if not marked:
            QMessageBox.information(self, "Aktionen für markierte Bücher",
                  "Markiere zuerst mindestens ein Buch in der Tabelle. "
                  "Mehrere Bücher wählst du mit Strg-/Shift-Klick aus.")
            return []
        # Ein Gruppenfilter blendet nur Tabellenzeilen aus; die Auswahl kann
        # sie je nach Qt-Version trotzdem enthalten. Ausgeblendete Zeilen
        # duerfen keine Aktion -- erst recht kein Loeschen -- ausloesen.
        rows = [(index, self.rows[index]) for index in marked
                if 0 <= index < len(self.rows)
                and not self.table.isRowHidden(index)]
        if predicate is not None and rows:
            rows = [(index, row) for index, row in rows if predicate(row)]
            if not rows and empty_text:
                QMessageBox.information(self, empty_title, empty_text)
        return rows

    def choose_row_action(self):
        """Eine Stelle für alle Aktionen auf markierte Zeilen.

        Aktionen für markierte Bücher sind hier zusammengefasst; auch Upload,
        Buchangaben und Lesestatus sind verfügbar.
        """
        marked = self._marked_rows()
        if not marked: return
        menu = QMenu(self)
        actions = {}
        for label, method, args, predicate in self.ROW_ACTIONS:
            if not any(predicate(row) for _index, row in marked): continue
            actions[menu.addAction(label)] = (method, args)
        position = self.row_actions.mapToGlobal(self.row_actions.rect().bottomLeft())
        chosen = menu.exec(position)
        handler = actions.get(chosen)
        if handler is None: return
        method, args = handler
        getattr(self, method)(*args)

    def set_column_for_marked_rows(self, key, value, summary):
        """Eine Spalte für alle markierten Zeilen setzen.

        Dieselbe Wirkung wie die Auswahl je Zeile, nur für viele auf einmal:
        passt die Spalte nicht zur Zeile, wird sie gezählt und ausgelassen.
        Geschrieben wird weiterhin erst mit «Änderungen synchronisieren».
        """
        marked = self._marked_rows()
        if not marked: return
        changed = sum(
            self._set_row_choice(index, key, bool(value), caps)
            for index, row in marked
            if (caps := row_capabilities(row)).get(key))
        skipped = len(marked) - changed
        self._update_summary()
        if not changed:
            self._set_feedback("")
            count = skipped or len(marked)
            QMessageBox.information(self, "Nichts geändert",
                  "Nichts geändert: %d markierte %s %s."
                  % (count, plural(count, "Buch", "Bücher"), summary))
            return
        feedback = "%s für %d von %d markierten Büchern%s." % (
            self.ACTION_LABELS.get((key, bool(value)), "Aktion ausgeführt"),
            changed, len(marked), "; %d übersprungen" % skipped if skipped else "")
        self._set_feedback(feedback)

    def _set_row_choice(self, index, key, value, caps=None):
        self._fill_remaining_rows()
        row = self.rows[index]
        caps = row_capabilities(row) if caps is None else caps
        if not caps.get(key): return False
        column = self.ACTION_KEYS.index(key)
        if key == "read":
            state = row["read"]
            if state.chosen == bool(value): return False
            state.chosen = bool(value)
        else:
            if bool(row.get(key)) == bool(value): return False
            row[key] = bool(value)
        self._set_check_quietly(index, column, bool(value))
        return True

    def _sort_by_column(self, column):
        if not 0 <= column < len(self.COLUMNS): return
        # Die Zeilen sind die einzige Quelle der Auswahl; die Check-Zellen
        # entstehen beim Neuaufbau aus ihnen.
        if self._sort_column == column:
            self._sort_descending = not self._sort_descending
        else:
            self._sort_column = column
            self._sort_descending = False
        ordered = sorted(self.rows, key=self.COLUMNS[column].sort_key, reverse=self._sort_descending)
        self.table.horizontalHeader().setSortIndicator(
            column, Qt.SortOrder.DescendingOrder if self._sort_descending
            else Qt.SortOrder.AscendingOrder)
        self._rebuild_table(ordered)

    def _build_action_items(self, row_index, row, has_book, in_cloud):
        caps = row_capabilities(row)
        ignored = bool(row.get("ignored"))
        delete_cloud = _IS_DELETED(row)
        disabled_tooltips = {
            "upload": ("Nur in tolino – es gibt keine Calibre-Datei zum "
                       "Hochladen." if not has_book else
                       "Kein Buchformat aus den Upload-Formaten vorhanden."),
            "metadata": ("Nur in Calibre – es gibt in tolino nichts zu "
                         "aktualisieren." if has_book else
                         "Kein Calibre-Buch – nichts zu aktualisieren."),
            "read": ("Lesestatus unbekannt – nicht geladen." if in_cloud else
                     "Geht erst, wenn das Buch in tolino liegt."),
        }
        for column, key in enumerate(self.ACTION_KEYS):
            enabled = caps[key]
            tooltip = self.ACTION_TOOLTIPS[key]
            disabled_tooltip = disabled_tooltips[key]
            item = QTableWidgetItem("")
            # Checkbar bleibt das Feld auch deaktiviert: Qt zeichnet das
            # Kästchen dann grau, statt es ganz zu verstecken.
            flags = item.flags() | Qt.ItemFlag.ItemIsUserCheckable
            if enabled:
                flags |= Qt.ItemFlag.ItemIsEnabled
            else:
                flags &= ~Qt.ItemFlag.ItemIsEnabled
            item.setFlags(flags)
            # Eine deaktivierte Aktion nie angehakt zeigen -- sonst sähe eine
            # ignorierte oder zum Löschen markierte Zeile ausgewählt aus.
            item.setCheckState(Qt.CheckState.Checked if row_choice(row, key) and enabled else Qt.CheckState.Unchecked)
            if key == "upload" and row.get("match_reason") in ("title_only", "ambiguous"):
                tooltip = "Kann ein Duplikat erzeugen."
            item.setToolTip(
                self.IGNORED_TOOLTIP if ignored
                else tooltip if enabled
                else (self.DELETE_TOOLTIP if delete_cloud
                      else disabled_tooltip))
            self.table.setItem(row_index, column, item)

    def _row_display_values(self, row, has_book, in_cloud):
        notes = [str(row.get("explanation", "") or "")]
        if in_cloud and not row["read"].known:
            notes.append("Lesestatus unbekannt.")
        elif in_cloud and has_book and row.get("read_column"):
            local = row["read"].local
            notes.append("Calibre-Lesestatus: leer." if local is None
                         else "Calibre-Lesestatus: %s." % (
                             "gelesen" if local else "ungelesen"))
        if _IS_DELETED(row):
            notes.append("Wird beim Start aus tolino gelöscht.")
        progress = row.get("progress")
        return (
            "✓" if has_book else "", "✓" if in_cloud else "",
            row.get("title", ""), row.get("authors", ""),
            " ".join(part for part in notes if part),
            progress.text if progress is not None else "",
            row.get("isbn", ""), row.get("tolino_id", ""), row.get("uuid", ""),
        )

    def _rebuild_table(self, rows, resize_columns=False):
        import time
        _timing = os.environ.get("TOLINO_TIMING")
        _started = time.perf_counter()
        self.table.setUpdatesEnabled(False)
        try:
            self.rows = list(rows)
            self.table.setRowCount(0)
            self.table.setRowCount(len(self.rows))
            # Grosse Bibliotheken: erst die sichtbaren Zeilen fuellen, den
            # Rest in Chunks nachziehen. Sonst wartet der Dialog Sekunden,
            # bevor er ueberhaupt erscheint.
            self._next_row = 0
            self._fill_rows(min(len(self.rows), self.LAZY_INITIAL_ROWS))
            if len(self.rows) > self.LAZY_INITIAL_ROWS:
                QTimer.singleShot(0, self._fill_more_rows)
            # Bei grossen Bibliotheken kostet das Vermessen jeder Zelle
            # Sekunden; die festen Breiten aus _size_columns genuegen dort.
            _items_done = time.perf_counter()
            if resize_columns and len(self.rows) <= 300:
                self.table.resizeColumnsToContents()
            self._size_columns()
            self._apply_technical_visibility()
            self._apply_group_filter()
            if _timing:
                log_info("TIMING Tabelle: %d Zeilen, Zellen %.3fs, gesamt %.3fs"
                         % (len(self.rows), _items_done - _started,
                            time.perf_counter() - _started))
        finally:
            # Auch ein Fehler beim Aufbau darf die Tabelle nicht dauerhaft
            # unsichtbar lassen (setUpdatesEnabled bleibt sonst aus).
            self.table.setUpdatesEnabled(True)
        self._update_summary()

    LAZY_INITIAL_ROWS = 400
    LAZY_CHUNK = 400

    def _fill_rows(self, count):
        """Zeilen fuellen, ohne jede Zelle als Benutzeränderung zu werten.

        Qt meldet `setItem` als `itemChanged`; ohne den Schutz schriebe der
        Rueckruf den angezeigten Haken jeder Zeile in die Auswahl zurueck und
        liefe fuer jede Aktionszelle durch die Zusammenfassung aller Zeilen.
        Der Schutz gehoert hierher, damit auch das Nachfuellen ihn hat.
        """
        previous = self._syncing_checks
        self._syncing_checks = True
        try:
            end = min(len(self.rows), self._next_row + count)
            for row_index in range(self._next_row, end):
                row = self.rows[row_index]
                has_book = row.get("book_id") is not None
                in_cloud = bool(row.get("tolino_id"))
                self._build_action_items(row_index, row, has_book, in_cloud)
                values = self._row_display_values(row, has_book, in_cloud)
                for column, value in enumerate(values, len(self.ACTION_COLUMNS)):
                    self.table.setItem(
                        row_index, column, QTableWidgetItem(str(value or '')))
            self._next_row = end
        finally:
            self._syncing_checks = previous

    def _fill_remaining_rows(self):
        """Vor Sammelaktionen alle Zeilen fuellen, damit keine Zelle fehlt."""
        if self._next_row >= len(self.rows): return
        self.table.setUpdatesEnabled(False)
        try:
            self._fill_rows(len(self.rows))
        finally:
            self.table.setUpdatesEnabled(True)

    def _fill_more_rows(self):
        if self._next_row >= len(self.rows): return
        try:
            self._fill_rows(self.LAZY_CHUNK)
        except RuntimeError:
            # Der Dialog wurde waehrend des Nachfuellens geschlossen; die
            # Tabelle ist dann bereits geloescht.
            return
        if self._next_row < len(self.rows):
            QTimer.singleShot(0, self._fill_more_rows)

    def _size_columns(self):
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(self.HINT_COLUMN, QHeaderView.ResizeMode.Stretch)
        interactive = QHeaderView.ResizeMode.Interactive
        for column in range(self.TITLE_COLUMN):
            header.setSectionResizeMode(column, interactive)
            header.resizeSection(
                column, 120 if column == self.ACTION_KEYS.index("metadata") else 80)
        for column, width in ((self.TITLE_COLUMN, 160),
                              (self.AUTHORS_COLUMN, 90)):
            header.setSectionResizeMode(column, interactive)
            header.resizeSection(column, width)
        self._fit_title_column()

    def _fit_title_column(self):
        header = self.table.horizontalHeader()
        fixed = sum(header.sectionSize(column)
                    for column in range(len(self.COLUMNS))
                    if column not in (self.TITLE_COLUMN, self.HINT_COLUMN))
        available = self.table.viewport().width() - fixed
        if available > 0:
            # Titel und Hinweis teilen sich den freien Platz gleichmässig.
            header.resizeSection(self.TITLE_COLUMN, max(140, available // 2))

    def showEvent(self, event):
        QDialog.showEvent(self, event)
        self._fit_title_column()

    def resizeEvent(self, event):
        QDialog.resizeEvent(self, event)
        self._fit_title_column()

    def _apply_group_filter(self, *_args):
        selected = self.group_filter.currentData()
        for index, row in enumerate(self.rows):
            visible = selected is None or row.get("group") == selected
            self.table.setRowHidden(index, not visible)

    def _selection_counts(self):
        uploads = metadata = 0
        marked_read = marked_unread = deletions = undecided = 0
        # Kandidatenzeilen gehören zu ihrer Calibre-Zeile und werden nicht
        # ein zweites Mal als unklares Buch gezählt.
        candidates = {
            str(item) for row in self.rows
            if row.get("book_id") is not None and row.get("group") != "ignored"
            for item in (row.get("candidate_ids") or ())}
        for row in self.rows:
            # `group` traegt nur die Werte aus `comparison_group` bzw.
            # "ignored"; die Statusnamen aus «zu pruefen» kommen hier nie an.
            if row.get("group") == "review" and not _IS_DELETED(row):
                if (row.get("book_id") is not None
                        or str(row.get("tolino_id") or "") not in candidates):
                    undecided += 1
            caps = row_capabilities(row)
            if caps["delete"] and _IS_DELETED(row):
                deletions += 1
            if caps["upload"] and row.get("upload"):
                uploads += 1
            if caps["metadata"] and row.get("metadata"):
                metadata += 1
            if not caps["read"]: continue
            state = row["read"]
            if not state.changed: continue
            if state.chosen:
                marked_read += 1
            else:
                marked_unread += 1
        work = uploads + metadata + marked_read + marked_unread + deletions
        return {"uploads": uploads, "metadata": metadata,
                "read": marked_read, "unread": marked_unread,
                "deletions": deletions, "undecided": undecided,
                "work": work}

    def _update_summary(self, *_args):
        counts = self._selection_counts()
        uploads, metadata = counts["uploads"], counts["metadata"]
        marked_read, marked_unread = counts["read"], counts["unread"]
        deletions = counts["deletions"]
        changes, total = marked_read + marked_unread, counts["work"]
        open_points = open_point_count(self.rows)
        if self.summary is not None:
            books = len(self.rows)
            parts = [
                "%d %s" % (books, plural(books, "Buch", "Bücher")),
                "%d %s ausgewählt" % (total, plural(total, "Änderung", "Änderungen")),
            ]
            if open_points:
                parts.append("%d offene %s" % (
                    open_points, plural(open_points, "Punkt", "Punkte")))
            self.summary.setText("  ·  ".join(parts))
            self.summary.setToolTip(
                "Uploads: %d · Buchangaben: %d · Lesestatus: %d "
                "(davon %d gelesen, %d ungelesen) · Löschungen: %d"
                % (uploads, metadata, changes, marked_read, marked_unread, deletions))
        solve = getattr(self, "solve_button", None)
        if solve is not None:
            solve.setText("%s (%d)" % (OPEN_POINTS_TEXT, open_points)
                          if open_points else OPEN_POINTS_TEXT)
            solve.setEnabled(open_points > 0)
            scale_font(solve, bold=open_points > 0)
        if self.confirm is not None:
            self.confirm.setText("%s (%d)" % (SYNC_BUTTON_TEXT, total)
                                 if total else SYNC_BUTTON_TEXT)
            self.confirm.setEnabled(total > 0 or self.automatic_actions_enabled())

    # --- Cloud actions on the currently selected table row ---------------

    def _selected_row(self):
        selected = _selected_rows(self.table)
        if not selected:
            QMessageBox.information(self, "Buch auswählen",
                  "Markiere zuerst das Buch, für das du diese Aktion "
                  "ausführen möchtest.")
            return None
        if len(selected) > 1:
            QMessageBox.information(self, "Ein Buch auswählen",
                  "Diese Aktion gilt nur für ein Buch. Markiere genau ein "
                  "Buch in der Tabelle.")
            return None
        row_index = selected[0]
        if row_index >= len(self.rows): return None
        return self.rows[row_index]

    def _set_action_busy(self, busy, text=""):
        if not busy: self._call_thread = None
        _set_enabled(self, ("table", "confirm"), not busy)
        if busy:
            self.summary.setText(text or "Verbindung zu tolino …")
        else:
            self._update_summary()

    def _cloud_client(self):
        if self._cached_client is None:
            if self.client_factory is None:
                raise RuntimeError("Keine Anmeldung verfügbar.")
            self._cached_client = self.client_factory()
        return self._cached_client

    def download_selected(self):
        row = self._selected_row()
        if row is None: return
        _start_copy_download(self, row, self._cloud_client,
                             self._download_finished, self._download_failed,
                             self._set_action_busy)

    @gui_guard
    def _download_finished(self, result):
        self._set_action_busy(False)
        _write_download(self, self._download_path, result)

    @gui_guard
    def _download_failed(self, exc):
        self._set_action_busy(False)
        self._cached_client = None
        error_dialog(
            self, "Cloud-Download fehlgeschlagen",
            "Der Download ist fehlgeschlagen. Details stehen im Calibre-Log."
            "\n\n" + report_error(exc, "Download"), show=True)

    def delete_marked_from_cloud(self):
        """Markierte Cloud-Kopien zum Löschen vormerken.

        Gelöscht wird erst mit «Änderungen synchronisieren»; dort werden die
        konkreten Titel noch einmal bestätigt. Die Calibre-Bücher und ihre
        Dateien bleiben unangetastet.
        """
        self._cloud_delete(_DELETE_CLOUD)

    def clear_cloud_delete_for_marked_rows(self):
        """Löschmarkierung der markierten Zeilen wieder aufheben."""
        self._cloud_delete(_CLEAR_CLOUD)

    def _cloud_delete(self, method):
        """Löschmarkierungsaktion aus ihrem Deskriptor ausführen."""
        spec = _CLOUD_DELETE_SPECS[method]
        rows = self._marked_rows(spec.title, spec.message, spec.predicate)
        if rows:
            marked = {id(row) for _index, row in rows}
            for _index, row in rows:
                spec.action(row)
            self._rebuild_table(self.rows)
            self._reselect(marked)

    def _reselect(self, marked):
        """Auswahl nach dem Neuaufbau erhalten.

        Der Neuaufbau ersetzt alle Zellen; ohne diese Wiederherstellung
        verliert der Nutzer nach jedem Markieren die Auswahl und muss die
        Zeilen für ein Aufheben erneut suchen.
        """
        model = self.table.selectionModel()
        if model is None: return
        flags = (QItemSelectionModel.SelectionFlag.Select
                 | QItemSelectionModel.SelectionFlag.Rows)
        model.clearSelection()
        for index, row in enumerate(self.rows):
            if id(row) in marked:
                model.select(
                    self.table.model().index(index, self.TITLE_COLUMN), flags)


def _metadata_differs(local, remote):
    """Würde eine Buchangaben-Aktualisierung aus Calibre etwas ändern?"""
    for field in ("title", "authors"):
        value = normalize_match_text(local.get(field))
        if value and value != normalize_match_text(remote.get(field)):
            return True
    local_isbn = canonical_isbn(local.get("isbn"))
    return bool(local_isbn and local_isbn != canonical_isbn(remote.get("isbn")))


def _pairing_rows(rows):
    """Lokale Prüffälle, die eine manuelle Entscheidung brauchen."""
    for row in rows:
        if (row.get("book_id") is not None and row.get("group") == "review"
                and not row.get("ignored") and not _IS_DELETED(row)):
            yield row


def _action_rows(rows):
    """Calibre-Bücher mit Upload- oder Buchangaben-Entscheidung."""
    for row in rows:
        if (row.get("book_id") is not None and not row.get("ignored")
                and row.get("group") != "review" and not _IS_DELETED(row)
                and row.get("status") in ("new_in_calibre", "changed")):
            yield row


def _open_candidate_ids(rows):
    """Kopien, die noch als Kandidat einer offenen Calibre-Zeile gelten."""
    return {str(item) for row in _pairing_rows(rows)
            for item in (row.get("candidate_ids") or ())}


def _duplicate_groups(rows, claimed):
    """Titel mit mehreren tolino-Kopien, ohne Kandidaten offener Zeilen."""
    groups = {}
    for row in rows:
        if not row.get("tolino_id"): continue
        if (row.get("book_id") is None
                and str(row.get("tolino_id") or "") in claimed):
            continue
        title = str(row.get("title") or "").strip()
        if not title: continue
        key = str(row.get("normalized_title") or normalize_title(title))
        groups.setdefault(key, []).append(row)
    return sorted(
        ((members[0].get("title") or "Ohne Titel", members)
         for members in groups.values() if len(members) > 1),
        key=lambda item: str(item[0]).casefold())


def _other_copy_groups(rows, claimed):
    """Weitere tolino-Kopien: ohne Titel, nur in tolino, ohne Zuordnung."""
    def title(row):
        return str(row.get("title") or "").strip()
    titleless = [row for row in rows if row.get("tolino_id") and not title(row)]
    tolino_only = [row for row in rows if row.get("book_id") is None
                   and row.get("status") == "only_tolino" and title(row)]
    orphans = [row for row in rows if row.get("book_id") is None
               and row.get("status") == "review"
               and str(row.get("tolino_id") or "") not in claimed]
    seen = set()
    result = []
    for title, hint, members in (
            ("Kopien ohne Titel in tolino",
             "Lassen sich keinem Buch zuordnen.", titleless),
            ("Nur in tolino", _COPY_ACTIONS_HINT, tolino_only),
            ("Weitere tolino-Kopien",
             "Keinem Calibre-Buch zugeordnet.", orphans)):
        members = [row for row in members if id(row) not in seen]
        seen.update(id(row) for row in members)
        if members:
            result.append((title, hint, members))
    return result


def open_point_count(rows):
    """Zahl der Entscheidungen, die «Offene Punkte klären» zeigt."""
    claimed = _open_candidate_ids(rows)
    count = sum(1 for _row in _pairing_rows(rows))
    count += sum(1 for _row in _action_rows(rows))
    count += sum(len(members) for _title, members in _duplicate_groups(rows, claimed))
    count += sum(len(members) for _title, _hint, members in _other_copy_groups(rows, claimed))
    return count


class ProblemDialog(QDialog):
    """Dialog «Offene Punkte klären»: Entscheidungen zum Vergleich.

    Zuordnungen werden sofort gespeichert; Übertragungen und Löschungen
    starten erst mit «Änderungen synchronisieren».
    """

    def __init__(self, rows, on_pair=None, parent=None, client_factory=None,
                 on_ignore=None):
        QDialog.__init__(self, parent)
        self.setWindowTitle(OPEN_POINTS_TEXT)
        self.setMinimumSize(680, 480)
        self.resize(820, 600)
        self.rows = rows
        self.on_pair = on_pair
        self.on_ignore = on_ignore
        self.client_factory = client_factory
        self._cached_client, self._call_thread, self._download_path = None, None, ""
        self._cards = 0
        self._sections = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)
        self._text(layout,
            "Wähle je Fall die passende Aktion. Zuordnungen gelten sofort, "
            "alles andere erst mit «Änderungen synchronisieren».")
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        self.body_layout = QVBoxLayout(container)
        self.body_layout.setSpacing(10)
        scroll.setWidget(container)
        layout.addWidget(scroll, 1)
        buttons = QHBoxLayout()
        done = QPushButton("Fertig")
        done.setToolTip(
            "Schliesst dieses Fenster. Bereits gespeicherte Zuordnungen "
            "bleiben gespeichert; die übrige Auswahl bleibt im "
            "Vergleichsfenster erhalten.")
        done.clicked.connect(self.accept)
        buttons.addStretch(1)
        buttons.addWidget(done)
        layout.addLayout(buttons)
        self._populate()

    @staticmethod
    def _copy_label(row, isbn=True):
        parts = [str(row.get("title") or "Ohne Titel")]
        if str(row.get("authors") or "").strip():
            parts.append(str(row.get("authors")))
        if isbn and str(row.get("isbn") or "").strip():
            parts.append("ISBN %s" % row.get("isbn"))
        return " · ".join(parts)

    @classmethod
    def _remote_label(cls, row):
        return cls._copy_label({
            "title": row.get("remote_title"), "authors": row.get("remote_authors"),
            "isbn": row.get("remote_isbn")})

    def _add_section(self, title):
        """Abschnitt mit Überschrift und Trennlinie, nur bei Inhalt."""
        box = QWidget()
        policy = box.sizePolicy()
        policy.setHeightForWidth(True)
        box.setSizePolicy(policy)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(8, 6, 4, 12)
        layout.setSpacing(8)
        layout.addWidget(scale_font(QLabel(title), 1.05, bold=True))
        layout.addWidget(divider())
        self.body_layout.addWidget(box)
        self._sections.append(title)
        return layout

    @staticmethod
    def _separate(layout):
        """Dezente Linie zwischen zwei Fällen desselben Abschnitts."""
        if layout.count() > 2:
            layout.addSpacing(4)
            layout.addWidget(divider())

    @staticmethod
    def _indent(layout):
        body = QVBoxLayout()
        body.setContentsMargins(14, 0, 0, 0)
        body.setSpacing(4)
        layout.addLayout(body)
        return body

    def _case(self, layout, row):
        self._separate(layout)
        self._heading(layout, self._copy_label(row, isbn=False))
        return self._indent(layout)

    @staticmethod
    def _text(layout, text):
        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)
        return label

    @staticmethod
    def _heading(layout, text):
        label = QLabel(text)
        label.setWordWrap(True)
        scale_font(label, bold=True)
        layout.addWidget(label)
        return label

    @staticmethod
    def _button_row(layout, *buttons):
        row = QHBoxLayout()
        for button in buttons:
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)

    @staticmethod
    def _lead_label(lead, text):
        label = QLabel("<b>%s</b> %s" % (lead, text))
        label.setTextFormat(Qt.TextFormat.RichText)
        label.setWordWrap(True)
        return label

    def _decision_row(self, layout, buttons, lead, text):
        row = QHBoxLayout()
        for button in buttons:
            row.addWidget(button)
        row.addWidget(self._lead_label(lead, text), 1)
        layout.addLayout(row)

    def _compare_rows(self, layout, row):
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        pairs = [("Calibre", self._copy_label(row))]
        if row.get("remote_title") is not None:
            pairs.append(("tolino", self._remote_label(row)))
        for index, (name, text) in enumerate(pairs):
            grid.addWidget(scale_font(QLabel(name), bold=True), index, 0,
                           Qt.AlignmentFlag.AlignTop)
            value = QLabel(text)
            value.setWordWrap(True)
            grid.addWidget(value, index, 1)
        layout.addLayout(grid)

    @staticmethod
    def _action_button(text, tip, handler, enabled=True):
        button = QPushButton(text)
        button.setToolTip(tip)
        button.setEnabled(bool(enabled))
        button.clicked.connect(lambda _checked=False, call=handler: call())
        return button

    def _clear_body(self):
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                # Sofort ausblenden: deleteLater wirkt erst im nächsten
                # Event-Loop-Durchlauf und würde sonst alte und neue
                # Abschnitte kurz übereinander zeigen.
                widget.hide()
                widget.deleteLater()

    def _rebuild_index(self):
        """Nachschlagen einmal je Datenstand statt je Fall linear suchen."""
        self._remote_by_id = {}
        self._owner_titles = {}
        self._candidate_owners = {}
        for row in self.rows:
            tolino_id = str(row.get("tolino_id") or "")
            if row.get("book_id") is None:
                if tolino_id and not _IS_DELETED(row):
                    self._remote_by_id[tolino_id] = row
            elif tolino_id and tolino_id not in self._owner_titles:
                self._owner_titles[tolino_id] = (
                    str(row.get("title") or "Ohne Titel"))
        for row in _pairing_rows(self.rows):
            for item in row.get("candidate_ids") or ():
                self._candidate_owners.setdefault(
                    str(item), []).append(row)
        self._claimed = _open_candidate_ids(self.rows)

    def _candidate_rows(self, row):
        wanted = [str(item) for item in (row.get("candidate_ids") or ())]
        return [self._remote_by_id[item] for item in wanted
                if item in self._remote_by_id]

    def _owner_title(self, tolino_id):
        return self._owner_titles.get(str(tolino_id or ""), "")

    def _ignore_button(self, row):
        return self._action_button(
            "Konflikt ignorieren",
            'Lässt Calibre-Buch und tolino-Kopie unverändert. Der Konflikt wird nicht erneut gemeldet und nichts übertragen.',
            lambda: self.ignore_conflict(row), valid_book_uuid(row.get("uuid")))

    def _delete_button(self, row):
        marked = _IS_DELETED(row)
        button = self._action_button(
            "Doch behalten" if marked else "Löschen vormerken",
            'Hebt die Löschmarkierung wieder auf.' if marked else
            'Merkt diese tolino-Kopie zum Löschen vor. Gelöscht wird erst mit «Änderungen synchronisieren».',
            lambda: self.toggle_delete(row))
        shape = (QStyle.StandardPixmap.SP_BrowserReload if marked
                 else QStyle.StandardPixmap.SP_TrashIcon)
        button.setIcon(self.style().standardIcon(shape))
        return button

    def _download_button(self, row):
        button = self._action_button(
            "Herunterladen …",
            'Speichert diese tolino-Kopie als Datei. Der Speicherort wird abgefragt.',
            lambda: self.download_copy(row), row_capabilities(row)["download"])
        button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
        return button

    def _add_copy_line(self, layout, row, note=""):
        if layout.count():
            layout.addWidget(divider())
        line = QHBoxLayout()
        label = QLabel("•  " + self._copy_label(row) + (" – " + note if note else ""))
        label.setWordWrap(True)
        line.addWidget(label, 1)
        line.addWidget(self._download_button(row), 0, Qt.AlignmentFlag.AlignTop)
        line.addWidget(self._delete_button(row), 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(line)

    def _populate(self):
        self._clear_body()
        self._rebuild_index()
        self._cards, self._sections = 0, []
        self._add_assignment_cards()
        self._add_review_cards()
        self._add_duplicate_cards()
        self._add_other_cards()
        if not self._cards:
            self._text(self.body_layout, "Keine offenen Punkte.")
        self.body_layout.addStretch(1)
        # Sofort vermessen, sonst bleibt der Scrollbereich auf alter Höhe.
        self._relayout()
        QTimer.singleShot(0, self._relayout)

    def _relayout(self):
        try:
            container = self.body_layout.parentWidget()
            if container is None:
                return
            self.body_layout.invalidate()
            self.body_layout.activate()
            container.adjustSize()
            self.body_layout.activate()
        except RuntimeError:
            pass

    def _add_assignment_cards(self):
        layout = None
        for row in _pairing_rows(self.rows):
            candidates = self._candidate_rows(row)
            if candidates:
                layout = layout or self._add_section("Bücher zuordnen")
                self._add_pairing_case(layout, row, candidates)
                self._cards += 1
            elif not (row.get("match_reason") == "conflict"
                      and row.get("tolino_id")):
                layout = layout or self._add_section("Bücher zuordnen")
                self._add_fallback_case(layout, row)
                self._cards += 1

    def _add_pairing_case(self, layout, row, candidates):
        body = self._case(layout, row)
        reason = ("Mehrere tolino-Kopien passen." if row.get("match_reason") == "ambiguous"
                  else "Nur der Titel stimmt überein.")
        self._text(body, reason + " Die Zuordnung wird sofort gespeichert.")
        self._text(body, "Passende tolino-Kopie:")
        combo = QComboBox()
        for candidate in candidates:
            combo.addItem(self._copy_label(candidate),
                          str(candidate.get("tolino_id") or ""))
        body.addWidget(combo)
        connect = self._action_button(
            "Buch zuordnen",
            'Ordnet dieses Calibre-Buch der gewählten tolino-Kopie zu. '
            'Die Zuordnung wird sofort gespeichert.',
            lambda: self.pair(row, combo.currentData()),
            valid_book_uuid(row.get("uuid")))
        if not valid_book_uuid(row.get("uuid")):
            self._text(body, "Dieses Calibre-Buch hat keine gültige UUID und kann nicht dauerhaft zugeordnet werden.")
        self._button_row(body, connect)

    def _add_fallback_case(self, layout, row):
        body = self._case(layout, row)
        self._text(body, "Keine passende Buchkopie gefunden.")
        caps = row_capabilities(row)
        upload = self._action_button(
            "Als neues Buch hochladen",
            'Lädt die Calibre-Datei als neue Kopie hoch.' if caps["upload"]
            else 'Kein Buchformat aus den Upload-Formaten vorhanden.',
            lambda: self.fallback_upload(row), caps["upload"])
        self._button_row(body, upload)

    def _add_review_cards(self):
        layout = None
        for row in _pairing_rows(self.rows):
            if self._candidate_rows(row): continue
            if not (row.get("match_reason") == "conflict" and row.get("tolino_id")):
                continue
            layout = layout or self._add_section(
                "Buchangaben und Buchdateien prüfen")
            self._add_conflict_case(layout, row)
            self._cards += 1
        for row in _action_rows(self.rows):
            layout = layout or self._add_section(
                "Buchangaben und Buchdateien prüfen")
            self._add_action_case(layout, row)
            self._cards += 1

    def _add_conflict_case(self, layout, row):
        body = self._case(layout, row)
        self._compare_rows(body, row)
        body.addWidget(self._lead_label(
            "Buch hochladen ersetzt die tolino-Kopie:",
            "Lesestatus, Lesefortschritt und Sammlungen gehen verloren."))
        caps = row_capabilities(row)
        meta = self._action_button(
            "Buchangaben übernehmen",
            'Übernimmt Titel, Autor und ISBN aus Calibre in die tolino-Kopie.',
            lambda: self.apply_metadata(row), caps["metadata"])
        upload = self._action_button(
            "Buch hochladen",
            'Lädt die Calibre-Datei hoch und ersetzt die tolino-Kopie.'
            if caps["upload"] else
            'Kein Buchformat aus den Upload-Formaten vorhanden.',
            lambda: self.apply_upload(row), caps["upload"])
        self._button_row(body, meta, upload, self._ignore_button(row))

    def _add_action_case(self, layout, row):
        if row.get("status") == "new_in_calibre":
            self._add_upload_case(layout, row, "Noch nicht in tolino.")
        elif row.get("file_changed") or row.get("manual_action") == "upload":
            hint = "Die Buchdatei unterscheidet sich." if row.get("file_changed") else ""
            self._add_upload_case(layout, row, hint)
        else:
            self._add_metadata_case(layout, row)

    def _add_upload_case(self, layout, row, hint):
        body = self._case(layout, row)
        if hint:
            self._text(body, hint)
        if row.get("status") != "new_in_calibre":
            body.addWidget(self._lead_label(
                "Ersetzt die tolino-Kopie:",
                "Lesestatus, Lesefortschritt und Sammlungen gehen verloren."))
        selected = bool(row.get("upload"))
        button = self._action_button(
            "Upload zurücknehmen" if selected else "Zum Hochladen vormerken",
            'Hebt die Upload-Auswahl auf.' if selected
            else 'Lädt die Calibre-Datei beim Synchronisieren in tolino hoch.',
            lambda: self.set_upload(row, not selected), row_capabilities(row)["upload"])
        self._decision_row(body, (button,),
            "Vorgemerkt:" if selected else "Nicht vorgemerkt:",
            "wird beim Synchronisieren hochgeladen." if selected
            else "wird nicht hochgeladen.")

    def _add_metadata_case(self, layout, row):
        body = self._case(layout, row)
        self._compare_rows(body, row)
        selected = bool(row.get("metadata"))
        button = self._action_button(
            "Aktualisierung zurücknehmen" if selected else "Buchangaben übernehmen",
            'Hebt die Auswahl für die Buchangaben auf.' if selected
            else 'Übernimmt Titel, Autor und ISBN aus Calibre in die tolino-Kopie.',
            lambda: self.set_metadata(row, not selected), row_capabilities(row)["metadata"])
        self._decision_row(body, (button, self._ignore_button(row)),
            "Vorgemerkt:" if selected else "Nicht vorgemerkt:",
            "Titel, Autor und ISBN werden beim Synchronisieren aktualisiert." if selected
            else "tolino bleibt unverändert.")

    def _add_duplicate_cards(self):
        groups = _duplicate_groups(self.rows, self._claimed)
        if not groups: return
        layout = self._add_section("Doppelte Kopien in tolino")
        self._text(layout, _COPY_ACTIONS_HINT)
        for title, rows in groups:
            self._separate(layout)
            self._heading(layout, "«%s» · %d Kopien" % (title, len(rows)))
            copies = self._indent(layout)
            for row in rows:
                owner = self._owner_title(str(row.get("tolino_id") or ""))
                note = "Mit Calibre-Buch «%s» verbunden." % owner if owner else ""
                self._add_copy_line(copies, row, note)
                self._cards += 1

    def _add_other_cards(self):
        for title, hint, rows in _other_copy_groups(self.rows, self._claimed):
            layout = self._add_section(title)
            self._text(layout, hint)
            copies = self._indent(layout)
            for row in rows:
                self._add_copy_line(copies, row)
                self._cards += 1

    def _save_pair(self, row, tolino_id):
        key = valid_book_uuid(row.get("uuid"))
        if not key or not tolino_id: return False
        if self.on_pair is None: return True
        if self.on_pair(key, row.get("book_id"), tolino_id): return True
        QMessageBox.warning(
            self, "Nicht gespeichert",
            "Die Zuordnung konnte nicht gespeichert werden. Bitte erneut "
            "versuchen. Es wurde nichts geändert.")
        return False

    def _ensure_pair(self, row):
        return self._save_pair(row, str(row.get("tolino_id") or "").strip())

    def _save_ignore(self, row, tolino_id):
        key = valid_book_uuid(row.get("uuid"))
        if not key or not tolino_id: return False
        if self.on_ignore is None: return True
        if self.on_ignore(key, row.get("book_id"), tolino_id): return True
        QMessageBox.warning(
            self, "Nicht gespeichert",
            "Der Konflikt konnte nicht gespeichert werden. Bitte erneut "
            "versuchen. Es wurde nichts geändert.")
        return False

    def ignore_conflict(self, row):
        """Metadaten-Konflikt dauerhaft ignorieren; tolino bleibt unverändert."""
        tolino_id = str(row.get("tolino_id") or "").strip()
        if row.get("book_id") is None or not tolino_id or _IS_DELETED(row):
            return False
        if not self._save_ignore(row, tolino_id):
            return False
        if row.get("file_changed"):
            row["status"], row["group"], row["match_reason"] = "changed", "action", ""
            row["explanation"] = "Konflikt ignoriert – die Buchdatei unterscheidet sich."
        else:
            row["status"], row["group"], row["match_reason"] = "identical", "unchanged", "conflict_ignored"
            row["explanation"] = "Konflikt ignoriert – die tolino-Kopie bleibt unverändert."
        row["upload"] = row["metadata"] = False
        row["manual_action"] = ""
        self.feedback.setText(
            "Konflikt ignoriert: «%s». Die tolino-Kopie bleibt unverändert."
            % (row.get("title") or "Ohne Titel"))
        self._populate()
        return True

    def _release_candidates(self, candidate_ids, picked_id, paired_row):
        for candidate_id in candidate_ids:
            if candidate_id == picked_id: continue
            if any(other is not paired_row and not _IS_DELETED(other)
                   for other in self._candidate_owners.get(candidate_id, ())):
                continue
            row = self._remote_by_id.get(candidate_id)
            if row is not None and row.get("status") == "review":
                row["status"] = "only_tolino"
                row["group"] = "tolino_only"
                row["explanation"] = (
                    "Nur in tolino – kann heruntergeladen oder gelöscht werden.")

    def pair(self, row, tolino_id):
        """Calibre-Buch und tolino-Kopie dauerhaft verbinden."""
        tolino_id = str(tolino_id or "").strip()
        candidates = self._candidate_rows(row)
        candidate = next((item for item in candidates
                          if str(item.get("tolino_id") or "") == tolino_id), None)
        if candidate is None or not self._save_pair(row, tolino_id):
            return False
        candidate_ids = [str(item) for item in (row.get("candidate_ids") or ())]
        row.update(
            tolino_id=tolino_id, remote_title=candidate.get("title"),
            remote_authors=candidate.get("authors"), remote_isbn=candidate.get("isbn"),
            progress=candidate.get("progress"), file_changed=False,
            match_reason="manual", candidate_ids=[], stale_cloud_id="")
        row["read"].known = candidate["read"].known
        row["read"].cloud = candidate["read"].cloud
        row["read"].chosen = candidate["read"].cloud
        if _metadata_differs(row, candidate):
            row["status"] = "changed"
            row["group"] = "action"
            row["explanation"] = ("Manuell zugeordnet. Titel, Autor oder ISBN weichen ab – "
                                  "Buchangaben werden aus Calibre übernommen.")
            row["metadata"] = bool(row_capabilities(row)["metadata"])
            row["manual_action"] = "metadata"
        else:
            row["status"] = "identical"
            row["group"] = "unchanged"
            row["explanation"] = "Manuell zugeordnet – keine Unterschiede in den geprüften Angaben."
            row["metadata"] = False
            row["manual_action"] = ""
        row["upload"] = False
        if candidate in self.rows:
            self.rows.remove(candidate)
        self._release_candidates(candidate_ids, tolino_id, row)
        self.feedback.setText(
            "Zuordnung gespeichert: «%s» und tolino-Kopie «%s»." %
            (row.get("title") or "Ohne Titel", self._copy_label(candidate)))
        self._populate()
        return True

    def _mark_action(self, row, kind, status="changed"):
        """Status, Gruppe und Herkunft einer vorgemerkten Aktion setzen."""
        row.update(status=status, group="action", match_reason="manual",
                   manual_action=kind)

    def _stage(self, row, upload, metadata, feedback, explanation=None):
        """Auswahl und Erklärung einer Zeile setzen und Ansicht erneuern."""
        if upload is not None:
            row["upload"] = bool(upload)
        if metadata is not None:
            row["metadata"] = bool(metadata)
        if explanation is not None:
            row["explanation"] = explanation
        self.feedback.setText(feedback)
        self._populate()
        return True

    def _action_ready(self, row, kind, ensure_pair=True):
        if not row_capabilities(row)[kind] or _IS_DELETED(row):
            return False
        return self._ensure_pair(row) if ensure_pair else True

    def apply_metadata(self, row):
        """Konflikt: Buchangaben aus Calibre in die tolino-Kopie übernehmen."""
        if not self._action_ready(row, "metadata"): return False
        self._mark_action(row, "metadata")
        return self._stage(
            row, False, True,
            "Vorgemerkt: Buchangaben von «%s» werden mit «Änderungen synchronisieren» aktualisiert." % (row.get("title") or "Ohne Titel"),
            "Vorgemerkt: Titel, Autor und ISBN werden aus Calibre in tolino aktualisiert.")

    def apply_upload(self, row):
        """Konflikt: Calibre-Datei hochladen und die tolino-Kopie ersetzen."""
        if not self._action_ready(row, "upload"): return False
        self._mark_action(row, "upload")
        return self._stage(
            row, True, False,
            "Vorgemerkt: «%s» wird mit «Änderungen synchronisieren» hochgeladen und ersetzt die tolino-Kopie." % (row.get("title") or "Ohne Titel"),
            "Vorgemerkt: Die Calibre-Datei wird hochgeladen und ersetzt die tolino-Kopie.")

    def set_upload(self, row, enabled):
        """Upload-Auswahl einer Meldung umschalten."""
        if _IS_DELETED(row) or (enabled and not row_capabilities(row)["upload"]):
            return False
        title = row.get("title") or "Ohne Titel"
        if enabled:
            return self._stage(row, True, False,
                "Vorgemerkt: «%s» wird mit «Änderungen synchronisieren» hochgeladen." % title)
        return self._stage(row, False, None,
            "Nicht vorgemerkt: «%s» wird nicht hochgeladen." % title)

    def set_metadata(self, row, enabled):
        """Buchangaben-Auswahl einer Meldung umschalten."""
        if _IS_DELETED(row) or (enabled and not row_capabilities(row)["metadata"]):
            return False
        title = row.get("title") or "Ohne Titel"
        if enabled:
            return self._stage(row, False, True,
                "Vorgemerkt: Buchangaben von «%s» werden mit «Änderungen synchronisieren» aktualisiert." % title)
        return self._stage(row, None, False,
            "Nicht vorgemerkt: Buchangaben von «%s» bleiben unverändert." % title)

    def fallback_upload(self, row):
        """Zeile ohne passende tolino-Kopie als neue Kopie vormerken."""
        if not self._action_ready(row, "upload", ensure_pair=False): return False
        row["candidate_ids"] = []
        self._mark_action(row, "upload", status="new_in_calibre")
        return self._stage(
            row, True, False,
            "Vorgemerkt: «%s» wird als neue Kopie hochgeladen." % (row.get("title") or "Ohne Titel"),
            "Keine passende Buchkopie gefunden – Buch wird als neue Kopie hochgeladen.")

    def _cloud_client(self):
        if self._cached_client is None:
            factory = (self.client_factory
                       or getattr(self.parent(), "_cloud_client", None))
            if factory is None:
                raise RuntimeError("Keine Anmeldung verfügbar.")
            self._cached_client = factory()
        return self._cached_client

    def _set_download_busy(self, busy, text=""):
        if busy:
            self.feedback.setText(text)
            return
        self._call_thread = None
        self.feedback.setText("")

    def download_copy(self, row):
        """Diese tolino-Kopie aus dem Dialog heraus als Datei speichern."""
        return _start_copy_download(self, row, self._cloud_client,
            self._download_finished, self._download_failed, self._set_download_busy)

    @gui_guard
    def _download_finished(self, result):
        self._set_download_busy(False)
        _write_download(self, self._download_path, result)

    @gui_guard
    def _download_failed(self, exc):
        self._set_download_busy(False)
        self._cached_client = None
        parent = self.parent()
        if parent is not None:
            parent._cached_client = None
        error_dialog(
            self, "Cloud-Download fehlgeschlagen",
            "Der Download ist fehlgeschlagen. Details stehen im Calibre-Log."
            "\n\n" + report_error(exc, "Download"), show=True)

    def toggle_delete(self, row):
        """Löschmarkierung einer tolino-Kopie umschalten."""
        if _IS_DELETED(row):
            _CLOUD_DELETE_SPECS[_CLEAR_CLOUD].action(row)
            self.feedback.setText(
                "Löschmarkierung aufgehoben: «%s»." % self._copy_label(row))
        else:
            if not _CAN_DELETE(row): return False
            _CLOUD_DELETE_SPECS[_DELETE_CLOUD].action(row)
            self.feedback.setText(
                "Zum Löschen vorgemerkt: «%s». Gelöscht wird erst mit «Änderungen synchronisieren»." % self._copy_label(row))
        self._populate()
        return True

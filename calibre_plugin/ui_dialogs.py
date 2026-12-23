"""Vergleichsfenster und Dialog «Bücher prüfen»."""
import os
import time

from qt.core import (QCheckBox, QComboBox, QDialog, QEvent, QGridLayout,
                     QHBoxLayout, QHeaderView, QItemSelectionModel, QLabel,
                     QMenu, QMessageBox, QPushButton, QScrollArea, QStyle,
                     QStyledItemDelegate, QTableWidget, QTableWidgetItem,
                     QTimer, QVBoxLayout, QWidget, Qt)
from .comparison import comparison_sort_key
from .identifiers import valid_book_uuid
from .library import TOLINO_IGNORE_COLUMN
from .planning import plural
from .tolino import log_info
from .ui_common import (OPEN_POINTS_TEXT, SYNC_BUTTON_TEXT, _set_enabled,
                        divider, scale_font)
from .ui_compare_model import (
    ACTION_TEXT as _ACTION_TEXT, ROW_ACTIONS as _ROW_ACTIONS,
    ACTION_HINT, DISABLED_TIPS, DOWNLOAD_LABEL, DOWNLOAD_TIP, FILE_CHANGED_REASON,
    IGNORE_LABEL, IGNORE_TIP, LOSS_BODY, LOSS_LEAD, METADATA_REASON,
    NO_COPY_REASON, NO_TOLINO_REASON, PAIR_LABEL, PAIR_TIP, REPLACE_LEAD,
    UPLOAD_CHOSEN_REASON, _ACTION_SPECS, _CLEAR_CLOUD, _CLOUD_DELETE_SPECS,
    _Column, _DELETE_CLOUD, _IS_DELETED, _READ_COLUMN_TOOLTIP, _by_authors,
    _by_calibre, _by_cloud, _by_hint, _by_isbn, _by_progress, _by_title,
    _by_tolino_id, _by_uuid, _open_case_count, _scan_rows, action_label,
    action_tip, apply_metadata_row, apply_upload_row, delete_label, delete_tip,
    fallback_upload_row, ignore_row, pair_row, release_candidates,
    row_capabilities, row_choice, set_metadata_row, set_upload_row,
    toggle_delete_row)
from .ui_downloads import ClientSource, DownloadSession


def _selected_rows(table):
    return [index.row() for index in table.selectionModel().selectedRows()]


class _Feedback:
    """Gemeinsamer Rückmelde- und Download-Busy-Hook beider Dialoge."""

    def __init__(self, dialog, label, controls=(), busy_label=None, on_idle=None):
        self.dialog = dialog
        self.label = label
        self.controls = tuple(controls)
        self.busy_label = busy_label
        self.on_idle = on_idle

    def show(self, text):
        self.label.setText(text)
        self.label.setVisible(bool(text))

    def busy(self, busy, text=""):
        _set_enabled(self.dialog, self.controls, not busy)
        if busy:
            message = text or "Verbindung zu tolino …"
            if self.busy_label is not None:
                self.busy_label.setText(message)
            else:
                self.show(message)
        elif self.on_idle is not None:
            self.on_idle()
        else:
            self.show("")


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

    Links stehen **Hochladen** (Datei), **Buchangaben** (Titel, Autor und ISBN)
    oder **Lesestatus**. Die Spalten **Calibre** und **tolino** zeigen
    den Bestand; **Hinweis** erklärt die Zeile. Technische Angaben und
    Sammelaktionen sind getrennt erreichbar.
    """

    LAZY_INITIAL_ROWS = 400
    LAZY_CHUNK = 400
    ACTION_KEYS = tuple(spec.key for spec in _ACTION_SPECS)
    ACTION_COLUMNS = tuple((_Column(spec.label, spec.tooltip, spec.sort_key) for spec in _ACTION_SPECS))
    ACTION_TEXT = _ACTION_TEXT
    ACTION_TOOLTIPS = {spec.key: spec.tooltip for spec in _ACTION_SPECS}
    ACTION_TOOLTIPS['read'] = _READ_COLUMN_TOOLTIP + ' Im ausgewählten tolino-Konto änderbar.'
    DATA_COLUMNS = (
        _Column("Calibre", "Buch in Calibre vorhanden.", _by_calibre),
        _Column("tolino",
                "Buch im ausgewählten tolino-Konto vorhanden.", _by_cloud),
        _Column("Titel", "Titel", _by_title),
        _Column("Autor", "Autor", _by_authors),
        _Column("Hinweis", "Grund und Unterschiede des Vergleichs.",
                _by_hint),
        _Column("Fortschritt",
                "Lesefortschritt aus tolino (nur Anzeige, kein "
                "Rückschreiben).", _by_progress),
        _Column("ISBN", "ISBN (technisch, ausgeblendet)", _by_isbn, True),
        _Column("tolino-ID",
                "tolino-ID der tolino-Kopie (technisch, ausgeblendet)",
                _by_tolino_id, True),
        _Column("UUID",
                "Calibre-UUID (technisch, ausgeblendet)", _by_uuid, True),
    )
    COLUMNS = ACTION_COLUMNS + DATA_COLUMNS
    HEADERS = tuple(column.label for column in COLUMNS)
    TECHNICAL_COLUMNS = tuple((index for index, column in enumerate(COLUMNS) if column.technical))
    TITLE_COLUMN = HEADERS.index("Titel")
    AUTHORS_COLUMN = HEADERS.index("Autor")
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
    DELETE_TOOLTIP = 'Zum Löschen vorgemerkt – zuerst «%s».' % delete_label(True)
    TITLE_TEXT = "Calibre mit tolino vergleichen"
    INTRO_TIP = ("Wähle pro Buch: Hochladen (Buchdatei), Buchangaben "
                 "(Titel, Autor, ISBN) oder Lesestatus. Offene Fälle "
                 "klärst du unter «Bücher prüfen». Synchronisiert wird "
                 "erst mit «Änderungen synchronisieren».")

    ROW_ACTIONS = _ROW_ACTIONS

    @staticmethod
    def default_actions(row):
        """Vorschläge für Hochladen und Buchangaben dieser Zeile.

        Unsichere Zuordnungen bleiben unverändert, da ein Hochladen Duplikate
        erzeugen könnte. Auch eine geänderte Buchdatei wird nicht vorausgewählt:
        Hochladen ersetzt die tolino-Kopie und kann Lesestatus, Lesefortschritt
        und Sammlungen verlieren; die Auswahl trifft der Nutzer bewusst. Bücher
        ohne passendes Dateiformat erhalten keinen Hochladen-Vorschlag.
        """
        caps = row_capabilities(row)
        if not caps["usable"] or row.get("status") == "review": return (False, False)
        if row.get("book_id") is None or not row.get("tolino_id"):
            if row.get("stale_cloud_id"): return (False, False)
            return (caps["upload"], False)
        if row.get("status") == "changed":
            if row.get("file_changed"): return (False, False)
            return (False, caps["metadata"])
        return (False, False)

    def __init__(self, rows, parent=None, client_factory=None, options=None,
                 on_pair=None, on_ignore=None):
        QDialog.__init__(self, parent)
        self.setWindowTitle(self.TITLE_TEXT)
        self.on_pair = on_pair
        self.on_ignore = on_ignore
        self._technical_visible = False
        self.options = dict(options or {})
        self._syncing_checks = False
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
        self._feedback = _Feedback(
            self, self.action_feedback,
            ("table", "confirm", "row_actions", "solve_button",
             "recommend", "clear_selection"),
            busy_label=self.summary, on_idle=self._update_summary)
        # Eine Anmeldung fuer das ganze Fenster: jede Aktion loggte sonst neu
        # ein und rotierte dabei den Refresh-Token.
        self.downloads = DownloadSession(
            self, ClientSource(client_factory), self._feedback.busy)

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
            note = ("Spalte %s (Ja/Nein) anlegen: so gekennzeichnete Bücher "
                    "werden nicht hochgeladen." % TOLINO_IGNORE_COLUMN)
        self.note = QLabel(note)
        self.note.setWordWrap(True)
        self.note.setVisible(bool(note))
        layout.addWidget(self.note)

    def _build_toolbar(self, layout):
        self.group_filter = QComboBox()
        for label, key in self.GROUP_FILTERS:
            self.group_filter.addItem(label, key)
        self.group_filter.setToolTip('Filtert nach Aktion, tolino-Bestand, Prüfung oder unverändert.')
        self.group_filter.currentIndexChanged.connect(self._apply_group_filter)
        self.filter_label = QLabel("Anzeigen:")
        self.recommend = QPushButton("Vorschläge neu anwenden")
        self.recommend.setToolTip('Setzt Hochladen und Buchangaben für alle geeigneten Bücher auf die Vorschläge zurück. Eigene Auswahlen werden ersetzt.')
        self.clear_selection = QPushButton("Alle Aktionen zurücksetzen")
        self.clear_selection.setToolTip('Setzt Hochladen, Buchangaben, Lesestatus und Löschvormerkungen zurück. Gespeicherte Buchzuordnungen bleiben erhalten.')
        self.solve_button = QPushButton(OPEN_POINTS_TEXT)
        self.solve_button.setToolTip('Zeigt offene Fälle: Bücher zuordnen, Unterschiede prüfen, doppelte oder weitere tolino-Kopien.')
        self.row_actions = QPushButton("Aktionen für ausgewählte Bücher …")
        self.row_actions.setToolTip('Wähle ganze Tabellenzeilen mit Strg-/Shift-Klick aus; Strg+A wählt alle Zeilen.')
        for button in (self.recommend, self.clear_selection,
                       self.solve_button, self.row_actions):
            button.setAutoDefault(False)
        tools = QHBoxLayout()
        tools.addWidget(self.filter_label)
        tools.addWidget(self.group_filter)
        tools.addSpacing(8)
        tools.addWidget(self.row_actions)
        tools.addStretch(1)
        tools.addWidget(self.solve_button)
        layout.addLayout(tools)
        more = QHBoxLayout()
        more.addWidget(self.recommend)
        more.addWidget(self.clear_selection)
        more.addStretch(1)
        layout.addLayout(more)
        self.actions_hint = QLabel(ACTION_HINT)
        self.actions_hint.setWordWrap(True)
        scale_font(self.actions_hint, 0.9)
        layout.addWidget(self.actions_hint)

    def _build_footer(self, layout):
        self.action_feedback = QLabel()
        self.action_feedback.setWordWrap(True)
        self.action_feedback.setVisible(False)
        layout.addWidget(self.action_feedback)
        self.technical_toggle = QCheckBox('Technische Details')
        self.technical_toggle.setToolTip("Zeigt ISBN, tolino-ID und UUID als zusätzliche Spalten.")
        self.technical_toggle.toggled.connect(self._toggle_technical_columns)
        layout.addWidget(self.technical_toggle)
        self._apply_technical_visibility()
        layout.addWidget(divider())
        buttons = QHBoxLayout()
        self.confirm = QPushButton(SYNC_BUTTON_TEXT)
        self.confirm.setToolTip("Überträgt die ausgewählten Änderungen.")
        self.confirm.setMinimumHeight(36)
        self.confirm.setDefault(True)
        scale_font(self.confirm, 1.05, bold=True)
        cancel = QPushButton("Schliessen")
        cancel.setAutoDefault(False)
        cancel.setToolTip(
            "Schliesst den Vergleich ohne Synchronisierung. Nicht übertragene "
            "Auswahlen gehen verloren; gespeicherte Zuordnungen bleiben erhalten.")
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
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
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

    def _marked_rows(self, empty_title=None, empty_messages=None, predicate=None):
        marked = _selected_rows(self.table)
        if not marked:
            QMessageBox.information(self, "Aktionen für ausgewählte Bücher",
                  "Wähle zuerst mindestens ein Buch in der Tabelle aus. "
                  "Mehrere Bücher wählst du mit Strg-/Shift-Klick aus.")
            return []
        # Ein Gruppenfilter blendet nur Tabellenzeilen aus; die Auswahl kann
        # sie je nach Qt-Version trotzdem enthalten. Ausgeblendete Zeilen
        # duerfen keine Aktion -- erst recht kein Loeschen -- ausloesen.
        rows = [(index, self.rows[index]) for index in marked
                if 0 <= index < len(self.rows)
                and not self.table.isRowHidden(index)]
        if predicate is not None and rows:
            count = len(rows)
            rows = [(index, row) for index, row in rows if predicate(row)]
            if not rows and empty_messages:
                singular, many = empty_messages
                QMessageBox.information(self, empty_title,
                                        singular if count == 1 else many)
        return rows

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
            "upload": (DISABLED_TIPS["upload_no_book"] if not has_book
                       else action_tip("upload", "disabled")),
            "metadata": (DISABLED_TIPS["metadata_no_cloud"] if has_book
                         else DISABLED_TIPS["metadata_no_book"]),
            "read": (DISABLED_TIPS["read_unknown"] if in_cloud
                     else DISABLED_TIPS["read_no_cloud"]),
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
            # ignorierte oder für die Löschung vorgemerkte Zeile ausgewählt aus.
            item.setCheckState(Qt.CheckState.Checked if row_choice(row, key) and enabled else Qt.CheckState.Unchecked)
            if key == "upload" and row.get("match_reason") in ("title_only", "ambiguous"):
                tooltip = DISABLED_TIPS["upload_duplicate"]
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
            notes.append("Wird beim Synchronisieren aus tolino gelöscht.")
        progress = row.get("progress")
        return (
            "Ja" if has_book else "", "Ja" if in_cloud else "",
            row.get("title", ""), row.get("authors", ""),
            " ".join(part for part in notes if part),
            progress.text if progress is not None else "",
            row.get("isbn", ""), row.get("tolino_id", ""), row.get("uuid", ""),
        )

    def _rebuild_table(self, rows, resize_columns=False):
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
                    text = str(value or '')
                    item = QTableWidgetItem(text)
                    if text:
                        item.setToolTip(text)
                    self.table.setItem(row_index, column, item)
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
            header.resizeSection(column, 80)
        for key, width in (("upload", 100), ("metadata", 120), ("read", 100)):
            header.resizeSection(self.ACTION_KEYS.index(key), width)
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
        super().showEvent(event)
        self._fit_title_column()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_title_column()

    def _apply_group_filter(self, *_args):
        selected = self.group_filter.currentData()
        for index, row in enumerate(self.rows):
            visible = selected is None or row.get("group") == selected
            self.table.setRowHidden(index, not visible)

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

    def solve_uncertain(self):
        """Dialog «Bücher prüfen» öffnen und die Tabelle aktualisieren."""
        self._fill_remaining_rows()
        dialog = ProblemDialog(self.rows, on_pair=self.on_pair, parent=self,
                               on_ignore=self.on_ignore,
                               client_source=self.downloads.source)
        feedback = ""
        try:
            dialog.exec()
            feedback = dialog.feedback.text()
        finally:
            dialog.deleteLater()
        self._rebuild_table(self.rows)
        if feedback:
            self._feedback.show(feedback)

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
        Empfehlungen unverändert; für die Löschung vorgemerkte Zeilen unberührt.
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
        """(UUID, tolino-ID, Titel) der für die Löschung vorgemerkten tolino-Kopien."""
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

    def choose_row_action(self):
        """Eine Stelle für alle Aktionen auf ausgewählte Zeilen.

        Aktionen für ausgewählte Bücher sind hier zusammengefasst; auch
        Hochladen, Buchangaben und Lesestatus sind verfügbar.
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

    def set_column_for_marked_rows(self, key, value):
        """Eine Spalte für alle ausgewählten Zeilen setzen.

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
        feedback_template, empty = self.ACTION_TEXT[(key, bool(value))]
        if not changed:
            self._feedback.show("")
            singular, many = empty
            QMessageBox.information(self, "Nichts geändert",
                                    singular if len(marked) == 1 else many)
            return
        skipped_note = "; %d übersprungen" % skipped if skipped else ""
        self._feedback.show(
            feedback_template % (changed, len(marked), skipped_note))

    def _update_summary(self, *_args):
        scan = _scan_rows(self.rows, include_counts=True)
        counts, cases = scan.counts, scan.cases
        uploads, metadata = counts["uploads"], counts["metadata"]
        marked_read, marked_unread = counts["read"], counts["unread"]
        deletions = counts["deletions"]
        changes, total = marked_read + marked_unread, counts["work"]
        open_points = _open_case_count(cases)
        if self.summary is not None:
            books = len(self.rows)
            parts = [
                "%d %s" % (books, plural(books, "Buch", "Bücher")),
                "%d %s ausgewählt" % (total, plural(total, "Änderung", "Änderungen")),
            ]
            if open_points:
                parts.append("%d %s" % (
                    open_points,
                    plural(open_points, "offener Punkt", "offene Punkte")))
            self.summary.setText("  ·  ".join(parts))
            self.summary.setToolTip(
                "Hochladen: %d · Buchangaben: %d · Lesestatus: %d "
                "(davon %d gelesen, %d ungelesen) · Löschungen: %d"
                % (uploads, metadata, changes, marked_read, marked_unread, deletions))
        solve = getattr(self, "solve_button", None)
        if solve is not None:
            solve.setText("%s (%d)" % (OPEN_POINTS_TEXT, open_points)
                          if open_points else OPEN_POINTS_TEXT)
            solve.setEnabled(open_points > 0)
            scale_font(solve, bold=False)
        if self.confirm is not None:
            self.confirm.setText("%s (%d)" % (SYNC_BUTTON_TEXT, total)
                                 if total else SYNC_BUTTON_TEXT)
            self.confirm.setEnabled(total > 0 or self.automatic_actions_enabled())

    def download_selected(self):
        row = self._selected_row()
        if row is not None:
            return self.downloads.start(row)

    def delete_marked_from_cloud(self):
        """Ausgewählte tolino-Kopien für die Löschung vormerken.

        Gelöscht wird erst mit «Änderungen synchronisieren»; dort werden die
        konkreten Titel noch einmal bestätigt. Die Calibre-Bücher und ihre
        Dateien bleiben unangetastet.
        """
        self._cloud_delete(_DELETE_CLOUD)

    def clear_cloud_delete_for_marked_rows(self):
        """Löschvormerkung der ausgewählten Zeilen wieder aufheben."""
        self._cloud_delete(_CLEAR_CLOUD)

    def _cloud_delete(self, method):
        """Löschmarkierungsaktion aus ihrem Deskriptor ausführen."""
        spec = _CLOUD_DELETE_SPECS[method]
        rows = self._marked_rows(spec.title, spec.empty, spec.predicate)
        if rows:
            marked = {id(row) for _index, row in rows}
            for _index, row in rows:
                spec.action(row)
            self._rebuild_table(self.rows)
            self._reselect(marked)


class ProblemDialog(QDialog):
    """Dialog «Bücher prüfen»: Entscheidungen zum Vergleich.

    Zuordnungen werden sofort gespeichert; Hochladen, Buchangaben und
    Löschungen starten erst mit «Änderungen synchronisieren». Herunterladen
    startet sofort.
    """

    TITLE_TEXT = OPEN_POINTS_TEXT
    INTRO_TEXT = ("Zuordnungen werden sofort gespeichert. Hochladen, "
                  "Buchangaben ändern und Löschen erfolgen beim Synchronisieren. "
                  "Downloads starten sofort.")

    def __init__(self, rows, on_pair=None, parent=None, client_factory=None,
                 on_ignore=None, client_source=None):
        QDialog.__init__(self, parent)
        self.setWindowTitle(self.TITLE_TEXT)
        self.setMinimumSize(680, 480)
        self.resize(820, 600)
        self.rows = rows
        self.on_pair = on_pair
        self.on_ignore = on_ignore
        if client_source is None:
            parent_session = getattr(parent, "downloads", None)
            if parent_session is not None:
                client_source = parent_session.source
        layout = self._build_ui()
        self._feedback = _Feedback(self, self.feedback)
        self.downloads = DownloadSession(
            self, client_source or ClientSource(client_factory),
            self._feedback.busy)
        self._populate()
        self._build_footer(layout)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)
        heading = QLabel(self.TITLE_TEXT)
        scale_font(heading, 1.25, bold=True)
        layout.addWidget(heading)
        self._text(layout, self.INTRO_TEXT)
        self.feedback = QLabel()
        self.feedback.setWordWrap(True)
        self.feedback.setVisible(False)
        layout.addWidget(self.feedback)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        self.body_layout = QVBoxLayout(container)
        self.body_layout.setContentsMargins(2, 2, 4, 6)
        self.body_layout.setSpacing(6)
        scroll.setWidget(container)
        layout.addWidget(scroll, 1)
        return layout

    def _build_footer(self, layout):
        layout.addWidget(divider())
        buttons = QHBoxLayout()
        done = QPushButton("Zurück zum Vergleich")
        done.setAutoDefault(False)
        done.setToolTip(
            "Schliesst dieses Fenster. Gespeicherte Zuordnungen bleiben "
            "erhalten; die Auswahl im Vergleichsfenster bleibt bestehen.")
        done.clicked.connect(self.accept)
        buttons.addStretch(1)
        buttons.addWidget(done)
        layout.addLayout(buttons)

    # --- Bausteine der Fallliste -------------------------------------

    def _add_section(self, title):
        """Abschnitt mit Überschrift und dezenter Trennlinie."""
        box = QWidget()
        policy = box.sizePolicy()
        policy.setHeightForWidth(True)
        box.setSizePolicy(policy)
        layout = QVBoxLayout(box)
        layout.setContentsMargins(2, 8, 2, 4)
        layout.setSpacing(6)
        layout.addWidget(scale_font(QLabel(title), 1.12, bold=True))
        layout.addWidget(divider())
        self.body_layout.addWidget(box)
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
        body.setContentsMargins(12, 0, 0, 0)
        body.setSpacing(5)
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

    def _state_line(self, layout, selected, when_selected, when_unselected):
        layout.addWidget(self._lead_label(
            "Ausgewählt:" if selected else "Nicht ausgewählt:",
            when_selected if selected else when_unselected))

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

    def _compare_rows(self, layout, row):
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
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
        button.setAutoDefault(False)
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

    def _candidate_rows(self, row):
        wanted = [str(item) for item in (row.get("candidate_ids") or ())]
        return [self._remote_by_id[item] for item in wanted
                if item in self._remote_by_id]

    def _ignore_button(self, row):
        return self._action_button(
            IGNORE_LABEL, IGNORE_TIP,
            lambda: self.ignore_conflict(row), valid_book_uuid(row.get("uuid")))

    def _delete_button(self, row):
        marked = _IS_DELETED(row)
        button = self._action_button(
            delete_label(marked), delete_tip(marked),
            lambda: self.toggle_delete(row))
        shape = (QStyle.StandardPixmap.SP_BrowserReload if marked
                 else QStyle.StandardPixmap.SP_TrashIcon)
        button.setIcon(self.style().standardIcon(shape))
        return button

    def _download_button(self, row):
        enabled = row_capabilities(row)["download"]
        button = self._action_button(
            DOWNLOAD_LABEL, DOWNLOAD_TIP,
            lambda: self.download_copy(row), enabled)
        button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
        button.setEnabled(bool(enabled) and self.downloads.thread is None)
        self.downloads.buttons.append((button, bool(enabled)))
        return button

    def _add_copy_line(self, layout, row, note=""):
        if layout.count():
            layout.addSpacing(4)
            layout.addWidget(divider())
        line = QHBoxLayout()
        label = QLabel("•  " + self._copy_label(row) + (" – " + note if note else ""))
        label.setWordWrap(True)
        line.addWidget(label, 1)
        line.addWidget(self._download_button(row), 0, Qt.AlignmentFlag.AlignTop)
        line.addWidget(self._delete_button(row), 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(line)

    # --- Fallgruppen --------------------------------------------------

    def _populate(self):
        self._clear_body()
        self.downloads.buttons = []
        scan = _scan_rows(self.rows, include_index=True)
        pairing, actions, duplicates, others = scan.cases
        self._remote_by_id = scan.index["remote_by_id"]
        self._owner_titles = scan.index["owner_titles"]
        self._candidate_owners = scan.index["candidate_owners"]
        cards = self._add_cases(pairing, actions)
        cards += self._add_copy_cards(duplicates, others)
        if not cards:
            self._text(self.body_layout, "Keine offenen Punkte.")
        self.body_layout.addStretch(1)
        # Sofort vermessen, sonst bleibt der Scrollbereich auf alter Höhe.
        self._relayout()
        QTimer.singleShot(0, self._relayout)

    def _add_cases(self, pairing, actions):
        pairing_cases, fallbacks, conflicts = [], [], []
        metadata_rows, upload_rows = [], []
        for row in pairing:
            candidates = self._candidate_rows(row)
            if candidates:
                pairing_cases.append((row, candidates))
            elif row.get("match_reason") == "conflict" and row.get("tolino_id"):
                conflicts.append(row)
            else:
                fallbacks.append(row)
        for row in actions:
            if (row.get("status") == "new_in_calibre" or row.get("file_changed")
                    or row.get("manual_action") == "upload"):
                upload_rows.append(row)
            else:
                metadata_rows.append(row)
        cards = 0
        if pairing_cases:
            layout = self._add_section("Bücher zuordnen")
            for row, candidates in pairing_cases:
                self._add_pairing_case(layout, row, candidates)
                cards += 1
        if conflicts or metadata_rows:
            layout = self._add_section("Unterschiedliche Buchangaben")
            for row in conflicts:
                self._add_conflict_case(layout, row)
                cards += 1
            for row in metadata_rows:
                self._add_metadata_case(layout, row)
                cards += 1
        if fallbacks or upload_rows:
            layout = self._add_section("Bücher hochladen")
            for row in fallbacks:
                self._add_fallback_case(layout, row)
                cards += 1
            for row in upload_rows:
                self._add_upload_case(layout, row)
                cards += 1
        return cards

    def _add_pairing_case(self, layout, row, candidates):
        body = self._case(layout, row)
        reason = ("Mehrere tolino-Kopien passen."
                  if row.get("match_reason") == "ambiguous"
                  else "Keine eindeutige tolino-Kopie gefunden. Nur der Titel stimmt überein.")
        self._text(body, reason)
        pick = QHBoxLayout()
        pick.addWidget(QLabel("tolino-Kopie auswählen:"))
        combo = QComboBox()
        for candidate in candidates:
            combo.addItem(self._copy_label(candidate),
                          str(candidate.get("tolino_id") or ""))
        pick.addWidget(combo, 1)
        body.addLayout(pick)
        connect = self._action_button(
            PAIR_LABEL, PAIR_TIP,
            lambda: self.pair(row, combo.currentData()),
            valid_book_uuid(row.get("uuid")))
        if not valid_book_uuid(row.get("uuid")):
            self._text(body, "Dieses Calibre-Buch hat keine gültige UUID und kann nicht dauerhaft zugeordnet werden.")
        self._button_row(body, connect)

    def _add_fallback_case(self, layout, row):
        body = self._case(layout, row)
        self._text(body, NO_COPY_REASON)
        caps = row_capabilities(row)
        if not caps["upload"]:
            self._text(body, "Keine Calibre-Datei im gewählten Format vorhanden.")
        upload = self._action_button(
            action_label("upload"),
            action_tip("upload", "new") if caps["upload"]
            else action_tip("upload", "disabled"),
            lambda: self.fallback_upload(row), caps["upload"])
        self._button_row(body, upload)

    def _add_conflict_case(self, layout, row):
        body = self._case(layout, row)
        self._text(body, METADATA_REASON)
        self._compare_rows(body, row)
        caps = row_capabilities(row)
        meta = self._action_button(
            action_label("metadata"), action_tip("metadata", "select"),
            lambda: self.apply_metadata(row), caps["metadata"])
        upload = self._action_button(
            action_label("upload"),
            action_tip("upload", "replace") if caps["upload"]
            else action_tip("upload", "disabled"),
            lambda: self.apply_upload(row), caps["upload"])
        self._button_row(body, meta, upload, self._ignore_button(row))
        body.addWidget(self._lead_label(REPLACE_LEAD, LOSS_BODY))

    def _add_metadata_case(self, layout, row):
        body = self._case(layout, row)
        self._text(body, METADATA_REASON)
        self._compare_rows(body, row)
        selected = bool(row.get("metadata"))
        button = self._action_button(
            action_label("metadata", selected),
            action_tip("metadata", "deselect" if selected else "select"),
            lambda: self.set_metadata(row, not selected),
            row_capabilities(row)["metadata"])
        self._button_row(body, button, self._ignore_button(row))
        self._state_line(body, selected,
            "Titel, Autor und ISBN werden aus Calibre übernommen.",
            "Die tolino-Kopie bleibt unverändert.")

    def _add_upload_case(self, layout, row):
        body = self._case(layout, row)
        if row.get("status") == "new_in_calibre":
            reason = NO_TOLINO_REASON
        elif row.get("file_changed"):
            reason = FILE_CHANGED_REASON
        else:
            reason = UPLOAD_CHOSEN_REASON
        self._text(body, reason)
        selected = bool(row.get("upload"))
        button = self._action_button(
            action_label("upload", selected),
            action_tip("upload", "deselect" if selected else "select"),
            lambda: self.set_upload(row, not selected),
            row_capabilities(row)["upload"])
        self._button_row(body, button)
        if row.get("status") != "new_in_calibre":
            body.addWidget(self._lead_label(LOSS_LEAD, LOSS_BODY))
        self._state_line(body, selected,
            "Die Calibre-Datei wird hochgeladen.",
            "Es wird nichts hochgeladen.")

    def _add_copy_cards(self, duplicates, others):
        if not duplicates and not others:
            return 0
        layout = self._add_section("Weitere tolino-Kopien")
        cards = 0
        for title, rows in duplicates:
            self._separate(layout)
            self._heading(layout, "«%s» · %d Kopien" % (title, len(rows)))
            copies = self._indent(layout)
            for row in rows:
                tolino_id = str(row.get("tolino_id") or "")
                owner = self._owner_titles.get(tolino_id, "")
                note = "Mit Calibre-Buch «%s» verbunden." % owner if owner else ""
                self._add_copy_line(copies, row, note)
                cards += 1
        for title, hint, rows in others:
            self._separate(layout)
            self._heading(layout, title)
            if hint:
                self._text(layout, hint)
            copies = self._indent(layout)
            for row in rows:
                self._add_copy_line(copies, row)
                cards += 1
        return cards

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

    # --- Aktionen und Speichern ---------------------------------------

    def _show_feedback(self, feedback):
        self._feedback.show(feedback)
        self._populate()
        return True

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
            "Der Unterschied konnte nicht gespeichert werden. Bitte erneut "
            "versuchen. Es wurde nichts geändert.")
        return False

    def ignore_conflict(self, row):
        """Unterschied dauerhaft ignorieren; tolino-Kopie bleibt unverändert."""
        tolino_id = str(row.get("tolino_id") or "").strip()
        if row.get("book_id") is None or not tolino_id or _IS_DELETED(row):
            return False
        if not self._save_ignore(row, tolino_id):
            return False
        return self._show_feedback(ignore_row(row))

    def pair(self, row, tolino_id):
        """Calibre-Buch und tolino-Kopie dauerhaft verbinden."""
        tolino_id = str(tolino_id or "").strip()
        candidates = self._candidate_rows(row)
        candidate = next((item for item in candidates
                          if str(item.get("tolino_id") or "") == tolino_id), None)
        if candidate is None or not self._save_pair(row, tolino_id):
            return False
        candidate_ids = pair_row(row, candidate, tolino_id)
        if candidate in self.rows:
            self.rows.remove(candidate)
        release_candidates(self._remote_by_id, self._candidate_owners,
                           candidate_ids, tolino_id, row)
        return self._show_feedback(
            "«%s» wurde der tolino-Kopie «%s» zugeordnet." %
            (row.get("title") or "Ohne Titel", self._copy_label(candidate)))

    def _action_ready(self, row, kind, ensure_pair=True):
        if not row_capabilities(row)[kind] or _IS_DELETED(row):
            return False
        return self._ensure_pair(row) if ensure_pair else True

    def apply_metadata(self, row):
        """Unterschied: Buchangaben aus Calibre in die tolino-Kopie übernehmen."""
        if not self._action_ready(row, "metadata"): return False
        return self._show_feedback(apply_metadata_row(row))

    def apply_upload(self, row):
        """Ersetzen: Calibre-Datei hochladen und die tolino-Kopie ersetzen."""
        if not self._action_ready(row, "upload"): return False
        return self._show_feedback(apply_upload_row(row))

    def set_upload(self, row, enabled):
        """Hochladen-Auswahl einer Meldung umschalten."""
        feedback = set_upload_row(row, enabled)
        return False if feedback is None else self._show_feedback(feedback)

    def set_metadata(self, row, enabled):
        """Buchangaben-Auswahl einer Meldung umschalten."""
        feedback = set_metadata_row(row, enabled)
        return False if feedback is None else self._show_feedback(feedback)

    def fallback_upload(self, row):
        """Zeile ohne passende tolino-Kopie als neue Kopie auswählen."""
        if not self._action_ready(row, "upload", ensure_pair=False): return False
        return self._show_feedback(fallback_upload_row(row))

    def download_copy(self, row):
        """Diese tolino-Kopie aus dem Dialog heraus als Datei speichern."""
        return self.downloads.start(row)

    def toggle_delete(self, row):
        """Löschmarkierung einer tolino-Kopie umschalten."""
        feedback = toggle_delete_row(row, self._copy_label(row))
        return False if feedback is None else self._show_feedback(feedback)

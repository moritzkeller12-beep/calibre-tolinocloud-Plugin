"""Tabellen- und Auswahl-Controller für das Vergleichsfenster."""
import os

from qt.core import (QEvent, QHeaderView, QItemSelectionModel, QMessageBox,
                     QStyledItemDelegate, QTableWidget, QTableWidgetItem, QTimer, Qt)
from .ui_compare_model import _IS_DELETED, _scan_rows, row_capabilities, row_choice
from .ui_common import scale_font
from .tolino import log_info


def _selected_rows(table):
    return [index.row() for index in table.selectionModel().selectedRows()]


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


class InventoryTableMixin:
    """Baut und pflegt Vergleichstabelle, Sortierung, Filter und Auswahl."""

    LAZY_INITIAL_ROWS = 400
    LAZY_CHUNK = 400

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
            "upload": ("Nur in tolino – es gibt keine Calibre-Datei zum "
                       "Hochladen." if not has_book else
                       "Kein passendes Dateiformat vorhanden."),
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
            # ignorierte oder für die Löschung vorgemerkte Zeile ausgewählt aus.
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
            notes.append("Wird beim Synchronisieren aus tolino gelöscht.")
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

    def _selection_counts(self, *_args):
        """Auswahlzähler aus demselben Klassifikationslauf wie die offenen Fälle."""
        return _scan_rows(self.rows, include_counts=True).counts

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

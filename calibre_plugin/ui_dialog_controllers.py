"""Controller für Vergleichstabelle, Auswahl und Fallkarten."""
import os

from qt.core import (QComboBox, QEvent, QGridLayout, QHBoxLayout, QHeaderView,
                     QItemSelectionModel, QLabel, QMessageBox, QPushButton,
                     QStyle, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
                     QTimer, QVBoxLayout, QWidget, Qt)
from .identifiers import valid_book_uuid
from .tolino import log_info
from .ui_common import divider, scale_font
from .ui_compare_model import (
    COPY_ACTIONS_HINT, DISABLED_TIPS, DOWNLOAD_LABEL, DOWNLOAD_TIP,
    IGNORE_LABEL, IGNORE_TIP, PAIR_LABEL, PAIR_TIP, action_label, action_tip,
    delete_label, delete_tip, row_capabilities, row_choice, _IS_DELETED,
    _scan_rows)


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


class ProblemCardsMixin:
    """Baut die Fallkarten; Aktionen und Zustandsübergänge ruft der Dialog auf."""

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

    def _owner_title(self, tolino_id):
        return self._owner_titles.get(str(tolino_id or ""), "")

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
        self._cards = 0
        self.downloads.buttons = []
        scan = _scan_rows(self.rows, include_index=True)
        pairing, actions, duplicates, others = scan.cases
        self._remote_by_id = scan.index["remote_by_id"]
        self._owner_titles = scan.index["owner_titles"]
        self._candidate_owners = scan.index["candidate_owners"]
        self._add_assignment_cards(pairing)
        self._add_review_cards(pairing, actions)
        self._add_copy_cards(duplicates, others)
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

    def _add_assignment_cards(self, pairing):
        layout = None
        for row in pairing:
            candidates = self._candidate_rows(row)
            if candidates:
                layout = layout or self._add_section("Zuordnen")
                self._add_pairing_case(layout, row, candidates)
                self._cards += 1
            elif not (row.get("match_reason") == "conflict"
                      and row.get("tolino_id")):
                layout = layout or self._add_section("Zuordnen")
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
            PAIR_LABEL, PAIR_TIP,
            lambda: self.pair(row, combo.currentData()),
            valid_book_uuid(row.get("uuid")))
        if not valid_book_uuid(row.get("uuid")):
            self._text(body, "Dieses Calibre-Buch hat keine gültige UUID und kann nicht dauerhaft zugeordnet werden.")
        self._button_row(body, connect)

    def _add_fallback_case(self, layout, row):
        body = self._case(layout, row)
        self._text(body, "Keine passende tolino-Kopie gefunden.")
        caps = row_capabilities(row)
        upload = self._action_button(
            action_label("upload"),
            action_tip("upload", "new") if caps["upload"]
            else action_tip("upload", "disabled"),
            lambda: self.fallback_upload(row), caps["upload"])
        self._button_row(body, upload)

    def _add_review_cards(self, pairing, actions):
        layout = None
        for row in pairing:
            if self._candidate_rows(row): continue
            if not (row.get("match_reason") == "conflict" and row.get("tolino_id")):
                continue
            layout = layout or self._add_section("Unterschiede prüfen")
            self._add_conflict_case(layout, row)
            self._cards += 1
        for row in actions:
            layout = layout or self._add_section("Unterschiede prüfen")
            self._add_action_case(layout, row)
            self._cards += 1

    def _add_conflict_case(self, layout, row):
        body = self._case(layout, row)
        self._compare_rows(body, row)
        body.addWidget(self._lead_label(
            "Hochladen ersetzt die tolino-Kopie:",
            "Lesestatus, Lesefortschritt und Sammlungen gehen verloren."))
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
            action_label("upload", selected),
            action_tip("upload", "deselect" if selected else "select"),
            lambda: self.set_upload(row, not selected), row_capabilities(row)["upload"])
        self._decision_row(body, (button,),
            "Ausgewählt:" if selected else "Nicht ausgewählt:",
            "wird beim Synchronisieren hochgeladen." if selected
            else "wird nicht hochgeladen.")

    def _add_metadata_case(self, layout, row):
        body = self._case(layout, row)
        self._compare_rows(body, row)
        selected = bool(row.get("metadata"))
        button = self._action_button(
            action_label("metadata", selected),
            action_tip("metadata", "deselect" if selected else "select"),
            lambda: self.set_metadata(row, not selected), row_capabilities(row)["metadata"])
        self._decision_row(body, (button, self._ignore_button(row)),
            "Ausgewählt:" if selected else "Nicht ausgewählt:",
            "Titel, Autor und ISBN werden beim Synchronisieren aktualisiert." if selected
            else "Die tolino-Kopie bleibt unverändert.")

    def _add_copy_cards(self, duplicates, others):
        if not duplicates and not others:
            return
        layout = self._add_section("Weitere Kopien")
        self._text(layout, COPY_ACTIONS_HINT)
        for title, rows in duplicates:
            self._separate(layout)
            self._heading(layout, "«%s» · %d Kopien" % (title, len(rows)))
            copies = self._indent(layout)
            for row in rows:
                owner = self._owner_title(str(row.get("tolino_id") or ""))
                note = "Mit Calibre-Buch «%s» verbunden." % owner if owner else ""
                self._add_copy_line(copies, row, note)
                self._cards += 1
        for title, hint, rows in others:
            self._separate(layout)
            self._heading(layout, title)
            if hint:
                self._text(layout, hint)
            copies = self._indent(layout)
            for row in rows:
                self._add_copy_line(copies, row)
                self._cards += 1

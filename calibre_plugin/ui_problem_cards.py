"""Kartenaufbau für den Dialog «Bücher prüfen»."""
from qt.core import (QComboBox, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                     QStyle, QTimer, QVBoxLayout, QWidget, Qt)
from .identifiers import valid_book_uuid
from .ui_common import divider, scale_font
from .ui_compare_model import (
    DOWNLOAD_LABEL, IGNORE_LABEL, PAIR_LABEL, action_label, delete_label,
    row_capabilities, _IS_DELETED, _scan_rows)


_COPY_ACTIONS_HINT = (DOWNLOAD_LABEL + " speichert die Kopie sofort. Löschung vormerken "
                      "wirkt erst mit «Änderungen synchronisieren».")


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
            IGNORE_LABEL,
            'Lässt Calibre-Buch und tolino-Kopie unverändert. Der Unterschied wird nicht erneut gemeldet und nichts übertragen.',
            lambda: self.ignore_conflict(row), valid_book_uuid(row.get("uuid")))

    def _delete_button(self, row):
        marked = _IS_DELETED(row)
        button = self._action_button(
            delete_label(marked),
            'Hebt die Löschvormerkung wieder auf.' if marked else
            'Merkt diese tolino-Kopie zum Löschen vor. Gelöscht wird erst mit «Änderungen synchronisieren».',
            lambda: self.toggle_delete(row))
        shape = (QStyle.StandardPixmap.SP_BrowserReload if marked
                 else QStyle.StandardPixmap.SP_TrashIcon)
        button.setIcon(self.style().standardIcon(shape))
        return button

    def _download_button(self, row):
        enabled = row_capabilities(row)["download"]
        button = self._action_button(
            DOWNLOAD_LABEL,
            'Speichert diese tolino-Kopie sofort als Datei. Der Speicherort wird abgefragt.',
            lambda: self.download_copy(row), enabled)
        button.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_ArrowDown))
        button.setEnabled(bool(enabled) and self._call_thread is None)
        self._download_buttons.append((button, bool(enabled)))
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
        self._cards, self._download_buttons = 0, []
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
            PAIR_LABEL,
            'Ordnet dieses Calibre-Buch der gewählten tolino-Kopie zu. '
            'Die Zuordnung wird sofort gespeichert.',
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
            'Lädt die Calibre-Datei beim Synchronisieren als neue tolino-Kopie hoch.' if caps["upload"]
            else 'Kein passendes Dateiformat vorhanden.',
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
            action_label("metadata"),
            'Übernimmt Titel, Autor und ISBN beim Synchronisieren aus Calibre in die tolino-Kopie.',
            lambda: self.apply_metadata(row), caps["metadata"])
        upload = self._action_button(
            action_label("upload"),
            'Lädt die Calibre-Datei beim Synchronisieren hoch und ersetzt die tolino-Kopie.'
            if caps["upload"] else
            'Kein passendes Dateiformat vorhanden.',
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
            'Hebt die Auswahl für das Hochladen auf.' if selected
            else 'Lädt die Calibre-Datei beim Synchronisieren in tolino hoch.',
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
            'Hebt die Auswahl für die Buchangaben auf.' if selected
            else 'Übernimmt Titel, Autor und ISBN beim Synchronisieren aus Calibre in die tolino-Kopie.',
            lambda: self.set_metadata(row, not selected), row_capabilities(row)["metadata"])
        self._decision_row(body, (button, self._ignore_button(row)),
            "Ausgewählt:" if selected else "Nicht ausgewählt:",
            "Titel, Autor und ISBN werden beim Synchronisieren aktualisiert." if selected
            else "Die tolino-Kopie bleibt unverändert.")

    def _add_copy_cards(self, duplicates, others):
        if not duplicates and not others:
            return
        layout = self._add_section("Weitere Kopien")
        self._text(layout, _COPY_ACTIONS_HINT)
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

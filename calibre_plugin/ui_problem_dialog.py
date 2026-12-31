"""Dialog «Buecher pruefen»: offene Faelle entscheiden."""
from qt.core import (QComboBox, QDialog, QGridLayout, QHBoxLayout,
                     QLabel, QMessageBox, QPushButton, QScrollArea,
                     QStyle, QTimer, QVBoxLayout, QWidget, Qt)
from .identifiers import valid_book_uuid
from .ui_common import OPEN_POINTS_TEXT, divider, scale_font
from .ui_compare_model import (
    DOWNLOAD_LABEL, DOWNLOAD_TIP, FILE_CHANGED_REASON, IGNORE_LABEL,
    IGNORE_TIP, LOSS_BODY, LOSS_LEAD, METADATA_REASON, NO_COPY_REASON,
    NO_TOLINO_REASON, PAIR_LABEL, PAIR_TIP, REPLACE_LEAD,
    UPLOAD_CHOSEN_REASON, _IS_DELETED, _scan_rows, action_label,
    action_tip, apply_metadata_row, apply_upload_row, delete_label,
    delete_tip, fallback_upload_row, ignore_row, pair_row,
    release_candidates, row_capabilities, set_metadata_row,
    set_upload_row, toggle_delete_row)
from .ui_dialog_parts import _Feedback
from .ui_downloads import ClientSource, DownloadSession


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

"""Vergleichsfenster und Dialog «Bücher prüfen»."""
from qt.core import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel,
                     QMenu, QMessageBox, QPushButton, QScrollArea, QVBoxLayout,
                     QWidget, Qt)
from .identifiers import valid_book_uuid
from .ui_common import (OPEN_POINTS_TEXT, SYNC_BUTTON_TEXT, _set_enabled,
                        scale_font)
from .planning import plural
from .comparison import comparison_sort_key
from .library import TOLINO_IGNORE_COLUMN
from .ui_downloads import ClientSource, DownloadSession
from .ui_dialog_controllers import InventoryTableMixin, ProblemCardsMixin
from .ui_compare_model import (
    ACTION_TEXT as _ACTION_TEXT, ROW_ACTIONS as _ROW_ACTIONS,
    _ACTION_SPECS, _CLEAR_CLOUD, _CLOUD_DELETE_SPECS, _Column,
    _DELETE_CLOUD, _IS_DELETED, _READ_COLUMN_TOOLTIP, _by_authors,
    _by_calibre, _by_cloud, _by_hint, _by_isbn, _by_progress, _by_title,
    _by_tolino_id, _by_uuid, _open_case_count, _scan_rows,
    apply_metadata_row, apply_upload_row, delete_label, fallback_upload_row,
    ignore_row, pair_row, release_candidates, row_capabilities,
    set_metadata_row, set_upload_row, toggle_delete_row)


class InventoryDialog(InventoryTableMixin, QDialog):
    """Bestandsvergleich: pro Buch drei Aktionen zum Auswählen.

    Links stehen **Hochladen** (Datei), **Buchangaben** (Titel, Autor und ISBN)
    oder **Lesestatus**. Die Spalten **Calibre** und **tolino** zeigen
    den Bestand; **Hinweis** erklärt die Zeile. Technische Angaben und
    Sammelaktionen sind getrennt erreichbar.
    """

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
                 "(Titel, Autor, ISBN) oder Lesestatus. Unklare Fälle "
                 "klärst du unter «Bücher prüfen». Synchronisiert wird "
                 "erst mit «Änderungen synchronisieren».")

    ROW_ACTIONS = _ROW_ACTIONS

    @staticmethod
    def default_actions(row):
        """Vorschläge für Hochladen und Buchangaben dieser Zeile.

        Unsichere Zuordnungen bleiben unverändert, da ein Hochladen Duplikate
        erzeugen könnte. Bücher ohne passendes Dateiformat erhalten keinen
        Hochladen-Vorschlag.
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
        self.on_pair = on_pair
        self.on_ignore = on_ignore
        # Eine Anmeldung fuer das ganze Fenster: jede Aktion loggte sonst neu
        # ein und rotierte dabei den Refresh-Token.
        self.downloads = DownloadSession(
            self, ClientSource(client_factory), self._download_ui_busy)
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
        self.recommend.setFlat(True)
        self.clear_selection = QPushButton("Alle Aktionen zurücksetzen")
        self.clear_selection.setToolTip('Setzt Hochladen, Buchangaben, Lesestatus und Löschvormerkungen zurück. Gespeicherte Buchzuordnungen bleiben erhalten.')
        self.clear_selection.setFlat(True)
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

    def _set_feedback(self, text):
        self.action_feedback.setText(text)
        self.action_feedback.setVisible(bool(text))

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
            self._set_feedback("")
            singular, many = empty
            QMessageBox.information(self, "Nichts geändert",
                                    singular if len(marked) == 1 else many)
            return
        skipped_note = "; %d übersprungen" % skipped if skipped else ""
        self._set_feedback(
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
                parts.append("%d offene %s" % (
                    open_points, plural(open_points, "Punkt", "Punkte")))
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

    def _download_ui_busy(self, busy, text=""):
        _set_enabled(self, ("table", "confirm", "row_actions", "solve_button",
                            "recommend", "clear_selection"), not busy)
        if busy:
            self.summary.setText(text or "Verbindung zu tolino …")
        else:
            self._update_summary()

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


class ProblemDialog(ProblemCardsMixin, QDialog):
    """Dialog «Bücher prüfen»: Entscheidungen zum Vergleich.

    Zuordnungen werden sofort gespeichert; Hochladen, Buchangaben und
    Löschungen starten erst mit «Änderungen synchronisieren». Downloads
    starten sofort.
    """

    def __init__(self, rows, on_pair=None, parent=None, client_factory=None,
                 on_ignore=None, client_source=None):
        QDialog.__init__(self, parent)
        self.setWindowTitle(OPEN_POINTS_TEXT)
        self.setMinimumSize(680, 480)
        self.resize(820, 600)
        self.rows = rows
        self.on_pair = on_pair
        self.on_ignore = on_ignore
        if client_source is None:
            parent_session = getattr(parent, "downloads", None)
            if parent_session is not None:
                client_source = parent_session.source
        self.downloads = DownloadSession(
            self, client_source or ClientSource(client_factory),
            self._download_ui_busy)
        self._cards = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(8)
        self._text(layout,
            "Hier ordnest du Bücher zu, prüfst Unterschiede und verwaltest "
            "weitere tolino-Kopien.")
        self._text(layout,
            "Zuordnungen werden sofort gespeichert. Hochladen, Buchangaben "
            "ändern und Löschen erfolgen beim Synchronisieren. Downloads "
            "starten sofort.")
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
        done = QPushButton("Zurück zum Vergleich")
        done.setAutoDefault(False)
        done.setToolTip(
            "Schliesst dieses Fenster. Gespeicherte Zuordnungen bleiben "
            "erhalten; die Auswahl im Vergleichsfenster bleibt bestehen.")
        done.clicked.connect(self.accept)
        buttons.addStretch(1)
        buttons.addWidget(done)
        layout.addLayout(buttons)
        self._populate()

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
        self.feedback.setText(
            "«%s» wurde der tolino-Kopie «%s» zugeordnet." %
            (row.get("title") or "Ohne Titel", self._copy_label(candidate)))
        self._populate()
        return True

    def _show_feedback(self, feedback):
        self.feedback.setText(feedback)
        self._populate()
        return True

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

    def _download_ui_busy(self, busy, text=""):
        self.feedback.setText(text if busy else "")

    def download_copy(self, row):
        """Diese tolino-Kopie aus dem Dialog heraus als Datei speichern."""
        return self.downloads.start(row)

    def toggle_delete(self, row):
        """Löschmarkierung einer tolino-Kopie umschalten."""
        feedback = toggle_delete_row(row, self._copy_label(row))
        return False if feedback is None else self._show_feedback(feedback)

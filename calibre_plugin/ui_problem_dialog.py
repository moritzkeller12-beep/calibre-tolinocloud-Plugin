"""Dialog «Bücher prüfen»: offene Vergleichsfälle entscheiden."""
from qt.core import (QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                     QScrollArea, QVBoxLayout, QWidget)
from .identifiers import valid_book_uuid
from .ui_common import OPEN_POINTS_TEXT
from .ui_downloads import DownloadMixin
from .ui_problem_cards import ProblemCardsMixin
from .ui_compare_model import (
    apply_metadata_row, apply_upload_row, fallback_upload_row, ignore_row,
    pair_row, release_candidates, row_capabilities, set_metadata_row,
    set_upload_row, toggle_delete_row, _IS_DELETED)


class ProblemDialog(ProblemCardsMixin, DownloadMixin, QDialog):
    """Dialog «Bücher prüfen»: Entscheidungen zum Vergleich.

    Zuordnungen werden sofort gespeichert; Hochladen, Buchangaben und
    Löschungen starten erst mit «Änderungen synchronisieren». Downloads
    starten sofort.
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
        self._init_downloads(client_factory)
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

    def _set_download_busy(self, busy, text=""):
        if busy:
            self.feedback.setText(text)
        else:
            self._call_thread = None
            self.feedback.setText("")
        self._update_download_buttons(busy)

    def download_copy(self, row):
        """Diese tolino-Kopie aus dem Dialog heraus als Datei speichern."""
        return self._start_download(row, self._set_download_busy)

    def toggle_delete(self, row):
        """Löschmarkierung einer tolino-Kopie umschalten."""
        feedback = toggle_delete_row(row, self._copy_label(row))
        return False if feedback is None else self._show_feedback(feedback)

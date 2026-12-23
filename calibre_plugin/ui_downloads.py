"""Gemeinsamer Download-Lebenszyklus für Vergleichsfenster und «Bücher prüfen»."""
import re

from qt.core import QFileDialog, QMessageBox
from calibre.gui2 import error_dialog, info_dialog
from .tolino import log_warning, report_error, sanitize_error
from .ui_common import gui_guard, start_call


class DownloadSession:
    """Besitzt Client-Cache, Thread, Pfad, Buttons und Busy-Zustand eines Dialogs."""

    def __init__(self, owner, client_factory=None, on_busy=None):
        self.owner = owner
        self.client_factory = client_factory
        self.client = None
        self._call_thread = None
        self._call_worker = None
        self.path = ""
        self.buttons = []
        self.busy = False
        self._on_busy = on_busy

    @property
    def thread(self):
        return self._call_thread

    def cloud_client(self):
        """Eigene Anmeldung oder die des Elternfensters -- ohne zweiten Cache."""
        if self.client is not None:
            return self.client
        if self.client_factory is not None:
            self.client = self.client_factory()
            return self.client
        parent_session = getattr(self.owner.parent(), "downloads", None)
        if parent_session is not None and parent_session is not self:
            return parent_session.cloud_client()
        raise RuntimeError("Keine Anmeldung verfügbar.")

    def start(self, row):
        return start_copy_download(self, row)

    def _set_busy(self, busy, text=""):
        self.busy = bool(busy)
        if not busy:
            self._call_thread = None
        for button, enabled in self.buttons:
            try:
                button.setEnabled(bool(enabled) and not self.busy)
            except RuntimeError:
                pass
        if self._on_busy is not None:
            self._on_busy(self.busy, text)

    def _guarded(self, callback, *args):
        @gui_guard
        def invoke(*_args):
            return callback(*args)
        return invoke(self.owner)

    def _finished(self, result):
        self._guarded(self._write_result, result)

    def _failed(self, exc):
        self._guarded(self._report_failure, exc)

    def _write_result(self, result):
        self._set_busy(False)
        write_download(self.owner, self.path, result)

    def _report_failure(self, exc):
        self._set_busy(False)
        self.client = None
        parent = self.owner.parent()
        parent_session = getattr(parent, "downloads", None)
        if parent_session is not None and parent_session is not self:
            parent_session.client = None
        error_dialog(
            self.owner, "Download fehlgeschlagen",
            "Der Download ist fehlgeschlagen. Details stehen im Calibre-Log."
            "\n\n" + report_error(exc, "Download"), show=True)


def download_name(row):
    title = str(row.get("title") or "tolino-book")
    title = re.sub(r'[\\/:*?"<>|]', "_", title).strip(" .") or "tolino-book"
    return title + ".epub"


def start_copy_download(session, row):
    """Download starten; ein laufender Download wird nicht ein zweites Mal gestartet."""
    if session.thread is not None:
        return False
    tolino_id = str(row.get("tolino_id") or "").strip()
    if not tolino_id:
        QMessageBox.information(session.owner, "Buch nicht in tolino vorhanden",
              "Dieses Buch kann nicht aus tolino heruntergeladen werden, "
              "weil es im ausgewählten Konto nicht vorhanden ist.")
        return False
    path, _ = QFileDialog.getSaveFileName(
        session.owner, 'Buch herunterladen', download_name(row),
        'EPUB (*.epub);;PDF (*.pdf)')
    if not path: return False
    if session.thread is not None: return False
    session.path = path
    session._set_busy(True, "Buchdatei wird aus tolino geladen …")
    start_call(session, lambda: session.cloud_client().download(tolino_id),
               session._finished, session._failed)
    return True


def write_download(owner, path, result):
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
            owner, 'Buch herunterladen', target,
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

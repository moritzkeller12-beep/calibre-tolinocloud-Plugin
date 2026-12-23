"""Gemeinsamer Download-Weg für Vergleichsfenster und «Bücher prüfen»."""
import re

from qt.core import QFileDialog, QMessageBox
from calibre.gui2 import error_dialog, info_dialog
from .tolino import log_warning, sanitize_error
from .ui_common import start_call


def download_name(row):
    title = str(row.get("title") or "tolino-book")
    title = re.sub(r'[\\/:*?"<>|]', "_", title).strip(" .") or "tolino-book"
    return title + ".epub"


def start_copy_download(owner, row, get_client, on_done, on_failed, set_busy):
    """Download starten; ein laufender Download wird nicht ein zweites Mal gestartet."""
    if getattr(owner, "_call_thread", None) is not None:
        return False
    tolino_id = str(row.get("tolino_id") or "").strip()
    if not tolino_id:
        QMessageBox.information(owner, "Buch nicht in tolino vorhanden",
              "Dieses Buch kann nicht aus tolino heruntergeladen werden, "
              "weil es im ausgewählten Konto nicht vorhanden ist.")
        return False
    path, _ = QFileDialog.getSaveFileName(
        owner, 'Buch herunterladen', download_name(row),
        'EPUB (*.epub);;PDF (*.pdf)')
    if not path: return False
    if getattr(owner, "_call_thread", None) is not None: return False
    owner._download_path = path
    set_busy(True, "Buchdatei wird aus tolino geladen …")
    start_call(owner, lambda: get_client().download(tolino_id), on_done, on_failed)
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

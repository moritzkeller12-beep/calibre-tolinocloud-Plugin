"""Ergebnis eines Sync-Laufs sichern und melden -- ohne Widgets.

Die Funktionen arbeiten auf dem Dialog nur über einen Duck-Typ
(`gui.current_db`, `account_name`, `worker`, `finish_thread`) und schreiben
ausschliesslich über die Calibre-Schnittstelle und `config`. Ein Test dafür
braucht deshalb keinen Qt-Aufbau; das Dashboard ruft nur noch auf.
"""
from qt.core import QMessageBox

from calibre.gui2 import error_dialog, info_dialog
from .comparison import comparison_progress_updates, comparison_read_updates
from .config import account_by_name, load_state
from .identifiers import book_uuid, calibre_key
from .library import (column_state, library_scope, update_progress_status,
                      update_read_status, update_tolino_ids)
from .tolino import log_warning, sanitize_error
from .ui_common import (CANCEL_MESSAGE, SUCCEEDED_OUTCOME_KEYS,
                        sync_result_detail, sync_result_text)


def book_key_index(dashboard):
    """Return all book ids, their key->id mapping and id->state-key mapping.

    Calibre UUIDs are authoritative when present. The library-scoped
    fallback is only mapped for books whose UUID field contains a title or
    another non-UUID value; it never shadows a real UUID.
    """
    database = getattr(getattr(dashboard, "gui", None), "current_db", None)
    api = getattr(database, "new_api", None)
    if api is None:
        return [], {}
    book_ids = list(api.all_book_ids())
    uuids = api.all_field_for("uuid", book_ids) or {}
    scope = library_scope(database)
    mapping, key_of = {}, {}
    for book_id in book_ids:
        key = book_uuid(uuids.get(book_id))
        if key:
            mapping[key] = book_id
        else:
            key = calibre_key(book_id, scope)
            mapping.setdefault(key, book_id)
        key_of[book_id] = key
    return book_ids, mapping, key_of


def refresh_book_rows(dashboard, book_ids):
    """Betroffene Zeilen der Calibre-Ansicht neu zeichnen (best effort).

    Calibres `new_api.set_field` schreibt die Datenbank, ohne die Ansicht zu
    aktualisieren. Ohne diesen Aufruf zeigen die tolino-Spalten nach einem
    Lauf ihren alten Stand, bis etwas anderes die Zeilen neu zeichnet.
    """
    if not book_ids:
        return
    view = getattr(getattr(dashboard, "gui", None), "library_view", None)
    model = getattr(view, "model", None)
    if callable(model):
        model = model()
    refresh = getattr(model, "refresh_ids", None)
    if callable(refresh):
        try:
            refresh(tuple(sorted(book_ids, key=str)))
        except Exception as exc:
            log_warning("Calibre-Ansicht konnte nicht aktualisiert werden: %s"
                        % sanitize_error(exc))


def _write_columns(database, writers, on_failure):
    """Aktive Spalten einzeln schreiben; eine darf die andere nicht blockieren."""
    written = 0
    for enabled, label, write in writers:
        if not enabled:
            continue
        try:
            written += int(write(database))
        except Exception as exc:
            on_failure(label, exc)
    return written


def _refresh_written_rows(dashboard, *update_groups):
    """Zeilen aller geschriebenen Werte einmal neu zeichnen."""
    book_ids = {book_id for updates in update_groups
                for book_id, _value in updates or ()
                if book_id is not None}
    refresh_book_rows(dashboard, book_ids)


def write_reading_updates(dashboard, read_updates, progress_updates,
                          error_label):
    """Write confirmed values and refresh the affected rows once.

    Lesestatus und Fortschritt sind getrennte Spalten: ein Fehler in einer
    Spalte darf die andere nicht blockieren.
    """
    if not (read_updates or progress_updates):
        return 0
    try:
        database = dashboard.gui.current_db
    except Exception as exc:
        log_warning("%s: %s" % (error_label, sanitize_error(exc)))
        return 0
    written = _write_columns(
        database,
        ((bool(read_updates), "Lesestatus",
          lambda db: update_read_status(db, read_updates)),
         (bool(progress_updates), "Lesefortschritt",
          lambda db: update_progress_status(db, progress_updates))),
        lambda _label, exc: log_warning(
            "%s: %s" % (error_label, sanitize_error(exc))))
    if written:
        _refresh_written_rows(dashboard, read_updates, progress_updates)
    return written


def _mirror_state(dashboard, state, book_ids, book_ids_by_key, name, columns):
    """Konto-State in einem Durchlauf sammeln und vorhandene Spalten füllen.

    Alle Bücher beginnen als unbekannt; nur Werte des Kontos überschreiben
    sie. Eine gesperrte ID-Spalte blockiert die Lesespalten nicht.
    """
    id_updates = []
    read_updates = dict.fromkeys(book_ids)
    progress_updates = dict.fromkeys(book_ids)
    for key, entry in state.items():
        if not isinstance(entry, dict):
            continue
        book_id = book_ids_by_key.get(str(key))
        if book_id is None:
            continue
        if entry.get("tolino_id"):
            id_updates.append((book_id, entry["tolino_id"]))
        reading = entry.get("reading")
        if not isinstance(reading, dict):
            continue
        if isinstance(reading.get("read"), bool):
            read_updates[book_id] = reading["read"]
        progress = reading.get("progress")
        if isinstance(progress, dict) and "percent" in progress:
            progress_updates[book_id] = progress.get("percent")
    written = 0
    if columns["id"] and name:
        try:
            written = update_tolino_ids(
                dashboard.gui.current_db, id_updates, account_name=name)
        except Exception as exc:
            log_warning("tolino-IDs konnten nicht aktualisiert werden: %s"
                        % sanitize_error(exc))
        if written:
            refresh_book_rows(dashboard,
                              {book_id for book_id, _ in id_updates})
    return written, list(read_updates.items()), list(progress_updates.items())


def mirror_account_reading(dashboard, account_name=None):
    """Gespeicherte tolino-IDs und Lesewerte des Kontos in Calibre spiegeln.

    Gesetzt werden nur IDs aus dem Konto-State: eine gespeicherte ID erreicht
    die Spalte auch ohne abgeschlossenen Lauf, ein beim Schliessen
    abgebrochener Upload wird beim naechsten Oeffnen nachgezogen. Eine
    Zuordnung entfernt nur `persist_sync_result`; ohne eine dieser Spalten
    gibt es nichts zu schreiben, die Bibliothek wird gar nicht erst gelesen.
    """
    try:
        columns = column_state(dashboard.gui.current_db)
        if not (columns["id"] or columns["read"] or columns["progress"]):
            return 0
        name = str(account_name or getattr(dashboard, "account_name", "") or "")
        account = account_by_name(name) or {}
        state = load_state(account.get("state"))
        book_ids, book_ids_by_key, _key_of = book_key_index(dashboard)
        if not book_ids:
            return 0
        written, read_updates, progress_updates = _mirror_state(
            dashboard, state, book_ids, book_ids_by_key, name, columns)
        return written + write_reading_updates(
            dashboard, read_updates, progress_updates,
            "Lese-Spalten konnten nicht aktualisiert werden")
    except Exception as exc:
        log_warning("Konto-Spalten konnten nicht aktualisiert werden: %s"
                    % sanitize_error(exc))
        return 0


def mirror_comparison_reading(dashboard, comparison):
    """Bekannte Cloud-Lesewerte direkt nach dem Vergleich spiegeln.

    Der Konto-State bleibt die Quelle für den Konto-Wechsel; dieser direkte
    Weg stellt sicher, dass auch ein bereits vor dem Vergleich vorhandener
    Cloud-Stand in den Spalten ankommt.
    """
    return write_reading_updates(
        dashboard, comparison_read_updates(comparison),
        comparison_progress_updates(comparison),
        "Lesewerte konnten nicht nach Calibre gespiegelt werden")


def _stored_id_updates(dialog, updates, account_name):
    """(Buch, tolino-ID) aus dem gespeicherten Konto-Zustand.

    Welche Buecher ein Lauf betrifft, bestimmt sein Ergebnis; der Wert kommt
    aus dem Konto, denn `#tolino_id` spiegelt nur, was dort steht. So landet
    auch nach einem Fehlschlag keine tolino-ID in der Spalte, die der
    Zwischenstand nicht gesichert hat.
    """
    if not account_name or not updates:
        return []
    state = load_state((account_by_name(account_name) or {}).get("state"))
    _book_ids, _book_ids_by_key, key_of = book_key_index(dialog)
    found = []
    for book_id, _tolino_id in updates:
        entry = state.get(str(key_of.get(book_id)))
        # Fehlt das Buch im Konto, gibt es fuer dieses Konto keine Zuordnung
        # (etwa nach dem Loeschen): die Spalte wird geleert.
        found.append((book_id, entry.get("tolino_id")
                      if isinstance(entry, dict) else ""))
    return found


def persist_sync_result(dialog, updates, worker=None):
    """Tolino-IDs, Lesestatus und Fortschritt in Calibre spiegeln.

    Den Konto-Zustand sichern die Worker selbst; hier laufen nur die
    Calibre-Schreibvorgänge, einzeln abgesichert: ein Fehler in einer Spalte
    darf die anderen nicht blockieren. Anders als der additive Abgleich beim
    Öffnen (`mirror_account_reading`) leert dieser Weg auch Zuordnungen.
    `worker` ist der Worker DIESES Laufs:
    nach einem Thread-Timeout beim Schliessen ist `dialog.worker` schon leer.
    """
    worker = worker if worker is not None else getattr(dialog, "worker", None)
    dialog_account = str(getattr(dialog, "account_name", "") or "")
    account_name = str(getattr(worker, "account_name", None) or dialog_account)
    columns = getattr(getattr(worker, "context", None), "columns", {}) or {}
    # Die Bibliothek des Starts ist die einzige, in die dieser Lauf schreiben
    # darf: sonst landen tolino-IDs in einer anderen Bibliothek.
    start_scope = str(getattr(getattr(worker, "context", None),
                             "library_scope", "") or "")
    if start_scope:
        try:
            current_scope = library_scope(dialog.gui.current_db)
        except Exception as exc:
            current_scope = ""
            log_warning("Bibliothek konnte nicht bestimmt werden: %s"
                        % sanitize_error(exc))
        if current_scope != start_scope:
            log_warning("Bibliothek gewechselt: Sync-Lauf abgebrochen, es "
                        "wurde nichts gespeichert.")
            return ["Bibliothek gewechselt – Lauf abgebrochen"]
    writers = [
        # Zuordnungen erst hier bestimmen: ein Lesefehler gilt so als Fehler
        # dieser Spalte, und ohne tolino-ID-Spalte wird nichts vorbereitet.
        (bool(columns.get("id")), "tolino-IDs",
         lambda db: update_tolino_ids(
             db, _stored_id_updates(dialog, updates, account_name),
             account_name=account_name)),
    ]
    if account_name and account_name == dialog_account:
        writers.extend([
            (bool(columns.get("read")), "Lesestatus",
             lambda db: update_read_status(
                 db, list(getattr(worker, "read_updates", ()) or ()))),
            (bool(columns.get("progress")), "Lesefortschritt",
             lambda db: update_progress_status(
                 db, list(getattr(worker, "progress_updates", ()) or ()))),
        ])
    failures = []

    def _failed(label, exc):
        failures.append(label)
        log_warning("%s: Schreiben in Calibre fehlgeschlagen: %s"
                    % (label, sanitize_error(exc)))

    written = _write_columns(dialog.gui.current_db, writers, _failed)
    if written:
        _refresh_written_rows(
            dialog, updates, getattr(worker, "read_updates", ()),
            getattr(worker, "progress_updates", ()))
    return failures


def finish_sync(dialog, updates, worker=None):
    """Laufergebnis spiegeln und den Thread in jedem Fall beenden."""
    worker = worker if worker is not None else getattr(dialog, "worker", None)
    outcome = dict(getattr(worker, "outcome", None) or {})
    try:
        return outcome, persist_sync_result(dialog, updates, worker)
    finally:
        # Auch ein unerwarteter Fehler beim Schreiben in Calibre darf
        # den Dialog nicht im Zustand «läuft» zurücklassen.
        dialog.finish_thread()


def sync_failure_heading(outcome):
    """Titel und Vorsatz eines fehlerhaften Laufs.

    «Teilweise fehlgeschlagen» heisst: mindestens eine Aktion wurde wirklich
    übertragen. Der Unterschied gehört in Titel und Text.
    """
    succeeded = sum(int(outcome.get(key) or 0)
                    for key in SUCCEEDED_OUTCOME_KEYS)
    if succeeded:
        return "Teilweise fehlgeschlagen", "Teilweise abgeschlossen: "
    return "Fehlgeschlagen", "Fehlgeschlagen: "


def report(dialog, kind, title, text, log, detail=""):
    """Rückmeldung an einem offenen Fenster; sonst nur eine Logzeile.

    `kind` ist «info», «fehler» oder «warnung». Rückgabe: False, wenn nur
    protokolliert wurde -- der Aufrufer spart sich dann die UI-Arbeit.
    """
    # Ein Dialog auf einem geschlossenen Fenster blockiert den GUI-Thread;
    # Doubles ohne `isVisible` gelten als offen.
    visible = getattr(dialog, "isVisible", None)
    if visible is not None and not visible():
        log_warning("Fenster geschlossen; %s: %s"
                    % (log, sanitize_error(text)))
        return False
    if kind == "info":
        info_dialog(dialog, title, text, show=True, show_copy_button=False)
    elif kind == "warnung":
        QMessageBox.warning(dialog, title, text)
    else:
        error_dialog(dialog, title, text, det_msg=detail, show=True)
    return True


def report_sync(dialog, outcome, failures, message="", cancelled=False):
    """Ausgang eines Laufs melden: Speicherfehler, Abbruch, Fehler, Erfolg.

    `sync_completed` und `sync_failed` melden denselben Lauf, nur mit
    unterschiedlichem Einstieg -- deshalb eine Regel für beide.
    """
    outcome = outcome if isinstance(outcome, dict) else {}
    detail = sync_result_detail(outcome)
    result = sync_result_text(outcome, "")
    text_message = str(message or "")
    # Eine konkrete Fehlermeldung hat Vorrang vor einem Abbruchflag: sonst
    # verschluckte ein abgebrochener Lauf seinen eigenen Fehlergrund.
    error_message = bool(text_message) and text_message != CANCEL_MESSAGE
    cancellation = (bool(cancelled) or bool(outcome.get("cancelled"))
                    or text_message == CANCEL_MESSAGE)
    if failures:
        text = ("Nicht gespeichert: %s. Cloud-Änderungen bleiben bestehen; "
                "bitte den Bestand prüfen." % ", ".join(failures))
        if text_message:
            text = text_message + "\n\n" + text
        elif result:
            text += "\n\n" + result
        report(dialog, "fehler", "Speichern fehlgeschlagen", text,
               "Speichern fehlgeschlagen", detail)
    elif cancellation and not error_message:
        report(dialog, "info", "Abgebrochen",
               ("Abgebrochen. " + result) if result
               else "Abgebrochen. Es wurde nichts übertragen.",
               "Lauf abgebrochen")
    elif text_message:
        text = text_message
        if outcome.get("failed") and result:
            text += "\n\n" + result
        report(dialog, "fehler", sync_failure_heading(outcome)[0], text,
               "Sync fehlgeschlagen", detail)
    elif outcome.get("failed"):
        title, prefix = sync_failure_heading(outcome)
        report(dialog, "fehler", title, prefix + result, "Lauf fehlgeschlagen",
               detail)
    else:
        report(dialog, "info", "Fertig", sync_result_text(outcome, "Fertig"),
               "Lauf beendet")

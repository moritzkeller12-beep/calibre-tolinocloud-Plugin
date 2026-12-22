"""Gemeinsame Konstanten und Helfer der Oberfläche.

Qt-Namen importiert jedes UI-Modul direkt aus `qt.core`; hier liegt nur,
was mehrere Module teilen. Ein Qt-Stub in den Tests greift damit an
derselben Stelle wie der Produktivcode.
"""
import contextlib
import functools

from qt.core import QFrame, QObject, QThread, pyqtSignal


def _widget_deleted(widget):
    try:
        from qt.core import sip
    except ImportError:
        return False
    try:
        return bool(sip.isdeleted(widget))
    except (TypeError, RuntimeError):
        return False


def gui_guard(function):
    """GUI-Slot ausführen; ein bereits zerstörtes Fenster ist kein Fehler.

    Qt wirft RuntimeError, wenn ein Slot nach dem Schliessen des Fensters
    noch ein Widget anfasst. Das ist während des Calibre-Shutdowns normal.
    Ein echter RuntimeError aus dem Slot darf aber nicht verschluckt werden:
    deshalb wird nur bei nachweislich gelöschtem Widget geschluckt.
    """
    @functools.wraps(function)
    def guarded(*args, **kwargs):
        target = args[0] if args else None
        if target is not None and _widget_deleted(target): return None
        try:
            return function(*args, **kwargs)
        except RuntimeError:
            if target is not None and _widget_deleted(target): return None
            raise
    return guarded


def scale_font(widget, scale=1.0, bold=False):
    """Systemschrift beibehalten, nur Grösse und Gewicht ableiten."""
    font = widget.font()
    if scale != 1.0 and font.pointSizeF() > 0:
        font.setPointSizeF(font.pointSizeF() * scale)
    elif scale != 1.0 and font.pixelSize() > 0:
        font.setPixelSize(max(1, int(font.pixelSize() * scale)))
    font.setBold(bool(bold))
    widget.setFont(font)
    return widget


def divider():
    frame = QFrame()
    frame.setFrameShape(QFrame.Shape.HLine)
    frame.setFrameShadow(QFrame.Shadow.Sunken)
    return frame


CANCEL_MESSAGE = "Abgebrochen."
# Beschriftung und Tooltip der beiden Hauptknoepfe: Aufbau und Dashboard
# teilen sie, damit ein Textwechsel nicht an zwei Stellen nachgezogen wird.
LOGIN_BUTTON_TEXT = "Bei tolino anmelden"
LOGIN_BUTTON_TIP = "Öffnet ein Browserfenster zur Anmeldung."
COMPARE_BUTTON_TEXT = "Calibre mit tolino vergleichen"
COMPARE_BUTTON_TIP = "Vergleicht deine Calibre-Bibliothek mit tolino."
# Gemeinsame Beschriftungen: Vergleich, Dialog und Hinweise nennen dieselben Wörter.
SYNC_BUTTON_TEXT = "Änderungen synchronisieren"
OPEN_POINTS_TEXT = "Offene Punkte klären"

# Ergebnis-Zustände je Operation. "not_started" ist bewusst ein eigener
# Zustand: nach einem Fehler oder Abbruch darf der Bericht nicht so tun,
# als wäre nichts passiert -- und auch nicht, als wäre alles versucht worden.
OP_SUCCEEDED = "succeeded"
OP_SKIPPED = "skipped"
OP_FAILED = "failed"
OP_NOT_STARTED = "not_started"

# Ergebniszahlen eines Laufs: Schlüssel, sichtbare Beschriftung und ob der
# Schlüssel eine erfolgreich übertragene Aktion zählt. Worker, Bericht und
# Fehlerüberschrift lesen dieselbe Tabelle.
OUTCOME_FIELDS = (
    ("uploaded", "hochgeladen", True, "upload"),
    ("metadata", "Buchangaben", True, "metadata"),
    ("read_marked", "als gelesen markiert", True, "read"),
    ("read_unmarked", "als ungelesen markiert", True, "unread"),
    ("collections", "Sammlungen", True, "collection"),
    ("deleted", "gelöscht", True, "delete"),
    ("skipped", "übersprungen", False, None),
    ("failed", "Fehler", False, None),
)
OUTCOME_ZERO = tuple(((key, 0) for key, _label, _success, _kind in OUTCOME_FIELDS))
SUCCEEDED_OUTCOME_KEYS = tuple((key for key, _label, success, _kind in OUTCOME_FIELDS if success))
OUTCOME_BY_KIND = {kind: key for key, _label, _success, kind in OUTCOME_FIELDS if kind}

# Threads und Worker bleiben bis zum finished-Signal referenziert: `closeEvent`
# gibt seine Referenzen ab, waehrend eine `run()`-Methode noch laeuft.
_THREADS = []
_WORKERS = []


class CallWorker(QObject):
    """Run one value-only callback outside the GUI thread."""
    done = pyqtSignal(object)
    failed = pyqtSignal(object)

    def __init__(self, call):
        QObject.__init__(self)
        self.call = call

    def run(self):
        try:
            result = self.call()
        except Exception as exc:
            self.failed.emit(exc)
            return
        self.done.emit(result)


def start_worker(dialog, worker, thread, thread_name, worker_name,
                 stop_on=(), extra_slots=()):
    """Worker mit Thread verdrahten, Referenzen halten und starten."""
    worker.moveToThread(thread)
    thread.started.connect(worker.run)
    for signal in stop_on:
        signal.connect(thread.quit)
    for signal, slot in extra_slots:
        signal.connect(slot)
    thread.finished.connect(thread.deleteLater)
    _retain(_THREADS, thread, thread.finished)
    _retain(_WORKERS, worker, thread.finished)
    setattr(dialog, thread_name, thread)
    setattr(dialog, worker_name, worker)
    thread.start()
    return thread


def start_call(dialog, call, on_done, on_failed):
    """Einen Netzaufruf in einem eigenen QThread ausfuehren.

    `call` bekommt keine Widgets und keine Datenbank -- nur Werte, wie
    `PrepareWorker`. `on_done`/`on_failed` sind Methoden des Dialogs; Qt
    stellt sie in den GUI-Thread. Ohne Elternteil, damit ein geschlossenes
    Fenster keinen laufenden Thread zerstoert.
    """
    thread = QThread()
    worker = CallWorker(call)
    return start_worker(
        dialog, worker, thread, "_call_thread", "_call_worker",
        (worker.done, worker.failed),
        ((worker.done, on_done), (worker.failed, on_failed)))


def _discard_item(collection, item):
    for index, kept in enumerate(collection):
        if kept is item:
            del collection[index]
            return


def _retain(collection, item, finished):
    if not any(kept is item for kept in collection):
        collection.append(item)
        finished.connect(lambda: _discard_item(collection, item))


def _stop_thread(thread, timeout_ms=3000):
    if thread is None: return True
    with contextlib.suppress(RuntimeError):
        thread.quit()
    try:
        finished = bool(thread.wait(timeout_ms))
    except RuntimeError:
        finished = False
    if not finished:
        with contextlib.suppress(RuntimeError):
            thread.setParent(None)
        _retain(_THREADS, thread, thread.finished)
        with contextlib.suppress(RuntimeError):
            if thread.isFinished():
                _discard_item(_THREADS, thread)
    return finished


def _active_work_thread(dialog):
    return any((getattr(dialog, name, None) is not None for name in ('thread', 'prepare_thread', 'snapshot_thread')))


def _set_enabled(owner, names, enabled):
    for name in names:
        setter = getattr(getattr(owner, name, None), "setEnabled", None)
        if setter is None: continue
        setter(enabled)


def _apply_busy(dialog, busy):
    switchable = _active_work_thread(dialog)
    _set_enabled(dialog, ("account_new", "account_remove", "partner",
                          "login_button", "settings_button",
                          "hardware", "refresh", "formats"), not busy)
    # Während Vergleich/Sync bleibt die Kontoauswahl bedienbar. Das gilt
    # auch dann, wenn `_apply_busy` vor dem Setzen des Threads läuft.
    _set_enabled(dialog, ('account_quick', 'account_select'), not busy or switchable)


LOGIN_NEXT_STEP = "Anmeldung erneut starten; Details stehen im Calibre-Log."


def _failed_operations(outcome):
    return [item for item in outcome.get('operations') or () if isinstance(item, dict) and item.get('status') == OP_FAILED]


def _skip_followups(outcome):
    """Übersprungene Folgeschritte eines bereits gemeldeten Fehlers.

    Ein fehlgeschlagener Upload lässt seinen Metadatenschritt aus; dessen
    «übersprungen» ist keine zweite Störung, sondern die Folge des Fehlers,
    der im Bericht schon einzeln steht.
    """
    if not _failed_operations(outcome):
        return 0
    return sum(1 for item in outcome.get('operations') or ()
               if isinstance(item, dict)
               and item.get('status') == OP_SKIPPED
               and 'upload fehlgeschlagen' in str(
                   item.get('reason') or '').casefold())


def sync_result_text(outcome, prefix="Fertig"):
    """Kurzbilanz der erfolgreich übertragenen Aktionen."""
    outcome = outcome if isinstance(outcome, dict) else {}
    followups = _skip_followups(outcome)
    parts = []
    for key, label, _success, _kind in OUTCOME_FIELDS:
        count = int(outcome.get(key) or 0)
        if key == "skipped" and followups:
            count = max(0, count - followups)
        if count:
            parts.append("%d %s" % (count, label))
    text = ", ".join(parts)
    if prefix:
        text = ("%s: %s" % (prefix, text)) if text else prefix
    # Ein einzelner Fehler haelt den Lauf nicht mehr auf -- dann
    # muss der Bericht sagen, WELCHE Schritte es getroffen hat.
    failed = _failed_operations(outcome)
    if failed:
        text += "\n\nNicht abgeschlossen:\n" + "\n".join([_operation_line(item) for item in failed[:5]] + (["- … und %d weitere" % (len(failed) - 5)] if len(failed) > 5 else []))
    return text


def _operation_line(item):
    item = item if isinstance(item, dict) else {}
    # `error` ist immer der bereits bereinigte Text aus sanitize_error();
    # den Fehlercode ergänzt der Producer (`_fail` im Worker), nicht diese
    # Anzeige -- sonst stünde er bei manchen Texten zweimal da.
    detail = str(item.get("error") or "")
    return '- %s%s' % (item.get('label') or 'Schritt', ': ' + detail if detail else '')

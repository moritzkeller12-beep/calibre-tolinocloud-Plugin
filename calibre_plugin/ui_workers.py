"""Hintergrund-Worker für Vorbereitung, Synchronisierung und Anmeldung."""
import copy
from collections import Counter
from functools import partial

from qt.core import QObject, pyqtSignal
from .ui_common import CANCEL_MESSAGE, OP_FAILED, OP_NOT_STARTED, OP_SKIPPED, OP_SUCCEEDED, OUTCOME_BY_KIND, OUTCOME_ZERO
from .token_vault import TOKEN_VAULT
from .config import (account_by_name, account_secrets, load_state,
                     save_book_state)
from .errors import SETTINGS_WRITE_DETAIL
from .planning import (local_metadata, metadata_update_fields,
                       plan_collection_updates, remember_collection)
from .comparison import (compare_inventory, content_fingerprint,
                         metadata_fingerprint, reading_state,
                         reset_copy_state, store_reading_state)
from .identifiers import display_title, state_entry, valid_book_uuid
from .library import image_suffix
from .tolino import TolinoApiError, TolinoAuthError, TolinoError, log_info, log_warning, report_error, sanitize_error


class _CancellableWorker(QObject):
    """Gemeinsamer Abbruchschalter der Hintergrund-Worker."""

    cancelled = False

    def cancel(self):
        self.cancelled = True


class SyncWorker(_CancellableWorker):
    progress = pyqtSignal(int, int, str)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, context, jobs, removals, meta_updates=None,
                 series_map=None, read_changes=None, titles=None,
                 metadata=None, state=None, database=None):
        _CancellableWorker.__init__(self)
        # Alle Schreibvorgänge gehören zum Startkonto dieses Laufs.
        self.context = context
        self.account_name = self.context.account_name
        self.jobs, self.removals = list(jobs or ()), list(removals or ())
        self.meta_updates = list(meta_updates or ())
        self.series_map = dict(series_map or {})
        # (tolino-ID, Calibre-Nummer, gelesen?) je ausdrücklich gewählter
        # Änderung; leer heisst: Lesestatus und Spalte bleiben unverändert.
        self.read_changes = [
            (tolino_id, change[1], bool(change[2]),
             valid_book_uuid(change[3]) if len(change) > 3 else "")
            for change in (read_changes or ())
            if isinstance(change, (tuple, list)) and len(change) >= 3
            and (tolino_id := str(change[0] or "").strip())
        ]
        self.titles = {str(key): str(value) for key, value in (titles or {}).items() if value}
        self.metadata_by_uuid = {
            str(item["uuid"]): item
            for item in (metadata or {}).values()
            if isinstance(item, dict) and item.get("uuid")
        }
        # Der Worker ändert eine private Zustandskopie; `_state_base` ist der
        # Ausgangsstand, gegen den nur Änderungen gespeichert werden. Der
        # Zustand liegt in der Bibliothek des Laufs (`database`).
        self.database = database
        snapshot = state if isinstance(state, dict) else {}
        self.state = copy.deepcopy(snapshot)
        self._state_base = copy.deepcopy(snapshot)
        self.updates, self.read_updates = [], []
        # (Calibre-Nummer, None) für Kopien ohne alten Lesefortschritt.
        self.progress_updates, self.operations = [], []
        # Laufzustand: Client, Fortschritt und der Plan dieses Laufs.
        self._client, self._done, self._total = None, 0, 0
        self.outcome = dict(OUTCOME_ZERO, cancelled=False, operations=self.operations)

    # Abgeleitet statt gepflegt: `_drop_replaced_read_changes()` kürzt
    # `read_changes`, beide Listen müssen dann nicht nachgezogen werden.
    @property
    def read_marks(self):
        return [change[0] for change in self.read_changes if change[2]]

    @property
    def read_unmarks(self):
        return [change[0] for change in self.read_changes if not change[2]]

    def _label(self, book_uuid, book_id=None, title=""):
        text = str(title or '').strip() or self.titles.get(str(book_uuid), '')
        entry = self.state.get(str(book_uuid)) if isinstance(self.state, dict) else None
        if book_id is None and isinstance(entry, dict):
            book_id = entry.get("calibre_id")
        return display_title(text, book_id)

    def _add_operation(self, kind, label, status=OP_NOT_STARTED, **extra):
        operation = dict(extra, kind=kind, label=label, status=status)
        self.operations.append(operation)
        return operation

    def _finish_operation(self, operation, status, **extra):
        if operation is not None:
            operation.update(extra, status=status)

    def _refresh_counts(self):
        kinds, states = Counter(), Counter()
        for operation in self.operations:
            states[operation["status"]] += 1
            if operation["status"] == OP_SUCCEEDED:
                kinds[operation["kind"]] += int(operation.get("count") or 1)
        self.outcome.update({key: kinds[kind] for kind, key in OUTCOME_BY_KIND.items()})
        self.outcome.update(skipped=states[OP_SKIPPED], failed=states[OP_FAILED], cancelled=bool(self.cancelled))

    def _fail(self, operation, exc, fatal=False):
        detail = sanitize_error(exc, account_secrets(self.account_name) + (self._client.access if self._client else None,))
        code = getattr(exc, "code", "") if isinstance(exc, TolinoError) else ""
        if code and "(Code %s)" % code not in detail:
            detail += " (Code %s)" % code
        self._finish_operation(operation, OP_FAILED, error=detail)
        log_warning('Schritt gescheitert (%s): %s' % ((operation or {}).get('label') or '?', detail))
        if fatal and isinstance(exc, TolinoAuthError): raise exc

    def _checkpoint(self):
        if self.cancelled: raise _SyncCancelled()

    def _advance(self, text=None):
        self._done += 1
        if text is not None:
            self.progress.emit(self._done, self._total, text)

    def _step(self, operation, text, action, finish=None):
        self._checkpoint()
        self.progress.emit(self._done, self._total, text)
        try:
            result = action()
        except Exception as exc:
            self._fail(operation, exc, fatal=True)
            return False, None
        if finish is None:
            self._finish_operation(operation, OP_SUCCEEDED)
        else:
            finish(result)
        return True, result

    def _run_phase(self, operations, step):
        changed = False
        try:
            for operation in operations:
                changed = step(operation) or changed
        finally:
            if changed: self._persist_state()

    def _persist_state(self):
        if not self.account_name: return
        try:
            stored = save_book_state(self.database, self.account_name,
                                     self.state, self._state_base)
            detail = ""
        except Exception as exc:
            stored, detail = (False, sanitize_error(exc, account_secrets(self.account_name)))
        if not stored:
            raise TolinoError(
                "Der Sync-Zwischenstand konnte nicht gespeichert werden. "
                "Bereits durchgeführte Cloud-Änderungen bleiben bestehen; "
                "bitte vor einem erneuten Lauf den Cloud-Bestand prüfen.",
                short=("Der Sync-Zwischenstand konnte nicht gespeichert werden. "
                       "Cloud-Änderungen bleiben bestehen; bitte den Bestand "
                       "vor einem erneuten Lauf prüfen."),
                detail=detail or SETTINGS_WRITE_DETAIL)
        # Alles, was jetzt im Zustand steht, ist gesichert: der naechste
        # Schreibvorgang uebernimmt nur noch neue Aenderungen und laesst
        # fremde Aenderungen an denselben Feldern stehen.
        self._state_base = copy.deepcopy(self.state)

    def _copy_is_gone(self, deliverable_id):
        try:
            cloud_ids = {str(record.get('tolino_id')) for record in self._client.inventory() if isinstance(record, dict)}
        except TolinoAuthError:
            # Eine abgelehnte Anmeldung heisst nicht «schon geloescht»: der
            # Lauf muss daran scheitern, statt die Loeschung zu ueberspringen.
            raise
        except TolinoError:
            return False
        return str(deliverable_id) not in cloud_ids

    def _delete_or_skip(self, deliverable_id):
        try:
            self._client.delete(deliverable_id)
        except TolinoApiError as exc:
            text = (str(exc) + " " + str(exc.detail)).casefold()
            if exc.code != "N03": raise
            if "http 404" in text or self._copy_is_gone(deliverable_id): return False
            raise
        return True

    def _finish_delete(self, operation, deleted):
        self._finish_operation(
            operation, OP_SUCCEEDED if deleted else OP_SKIPPED,
            **({} if deleted else {"reason": "nicht mehr in der Cloud"}))

    def _plan_operations(self):
        self.meta_ops = []
        for update in self.meta_updates:
            fields = update.fields or {}
            self.meta_ops.append((update, self._add_operation(
                "metadata", "Buchangaben: %s"
                % self._label(update.book_uuid, update.book_id,
                              fields.get("title")),
                book_uuid=update.book_uuid)))
        self.upload_ops = []
        for job in self.jobs:
            self.upload_ops.append((job, self._add_operation(
                "upload", "Hochladen: %s (%s)" %
                (job.label(), job.format_name),
                book_uuid=job.book_uuid, format=job.format_name)))
        # Jeder Upload bekommt einen Metadaten-Schritt: tolino uebernimmt
        # Titel/Autor/ISBN nicht aus der Datei, sondern aus dem Dateinamen.
        # Ohne diesen Schritt meldet der naechste Vergleich einen Konflikt.
        self.upload_meta_ops = []
        for job in self.jobs:
            self.upload_meta_ops.append((job, self._add_operation(
                "metadata", "Buchangaben: %s" % job.label(),
                book_uuid=job.book_uuid)))
        self.delete_ops = []
        for book_uuid, tolino_id in self.removals:
            self.delete_ops.append((
                book_uuid, tolino_id, self._add_operation(
                    "delete", "Aus tolino löschen: %s"
                    % self._label(book_uuid, None,
                                  self.titles.get(str(tolino_id), "")),
                    book_uuid=book_uuid, tolino_id=str(tolino_id))))
        self.read_op = (self._add_operation(
            "read", "Als gelesen markieren", count=len(self.read_marks))
            if self.read_marks else None)
        self.unread_op = (self._add_operation(
            "unread", "Als ungelesen markieren",
            count=len(self.read_unmarks)) if self.read_unmarks else None)
        self._total = sum(map(len, (self.meta_ops, self.upload_ops,
                                    self.upload_meta_ops, self.delete_ops)))
        self._total += bool(self.read_op) + bool(self.unread_op)

    def _remove_replaced_copy(self, job):
        if not job.old_id: return
        operation = self._add_operation('delete', 'Alte Kopie löschen: %s' % job.label(), book_uuid=job.book_uuid)
        try:
            deleted = self._delete_or_skip(job.old_id)
        except Exception as exc:
            self._fail(operation, exc, fatal=True)
        else:
            self._finish_delete(operation, deleted)

    def _run_deletions(self):
        for book_uuid, tolino_id, operation in self.delete_ops:
            label = self._label(book_uuid, None, self.titles.get(str(tolino_id), ''))
            ok, deleted = self._step(
                operation, "Lösche aus tolino: %s" % label,
                partial(self._delete_or_skip, tolino_id),
                finish=partial(self._finish_delete, operation))
            if not ok:
                self._advance()
                continue
            entry = self.state.get(book_uuid)
            recorded = str(entry.get('tolino_id') or '') if isinstance(entry, dict) else ''
            if book_uuid and (not recorded or recorded == str(tolino_id)):
                if isinstance(entry, dict) and entry.get("calibre_id") is not None:
                    self.updates.append((entry.get("calibre_id"), ""))
                self.state.pop(book_uuid, None)
                self._persist_state()
            self._advance("Erledigt: %s" % label if deleted else None)

    def _drop_replaced_read_changes(self):
        kept = []
        for change in self.read_changes:
            tolino_id, _book_id, _wanted, book_uuid = change
            if book_uuid:
                entry = self.state.get(book_uuid)
                recorded = str(entry.get('tolino_id') or '').strip() if isinstance(entry, dict) else ''
                if recorded != tolino_id: continue
            kept.append(change)
        self.read_changes = kept

    def _run_read_marks(self, read_op, unread_op):
        self._drop_replaced_read_changes()
        actions = (
            (read_op, self.read_marks, True, "Als gelesen markiert"),
            (unread_op, self.read_unmarks, False, "Als ungelesen markiert"),
        )
        for operation, book_ids, finished, done_text in actions:
            if operation is None: continue
            operation["count"] = len(book_ids)
            if not book_ids:
                # Die Kopie wurde in diesem Lauf ersetzt oder gelöscht.
                self._finish_operation(operation, OP_SKIPPED, reason='Kopie ersetzt oder gelöscht')
                self._advance()
                continue
            ok, _result = self._step(
                operation, operation["label"],
                partial(self._client.mark_read_many, book_ids,
                        finished=finished))
            if ok:
                stored = False
                for _tolino, book_id, wanted, book_uuid in self.read_changes:
                    if wanted is not finished: continue
                    if book_id is not None:
                        self.read_updates.append((book_id, finished))
                    stored = self._store_read_state(book_uuid, finished) or stored
                if stored:
                    self._persist_state()
                self.progress.emit(self._done, self._total, done_text)
            self._advance()

    def _store_read_state(self, book_uuid, finished):
        key = valid_book_uuid(book_uuid)
        if not key: return False
        entry = state_entry(self.state, key, create=True)
        reading = reading_state(entry)
        if reading.get("read") is bool(finished): return False
        reading["read"] = bool(finished)
        return True

    def _load_collection_pairs(self, collection_ops):
        try:
            return self._client.collection_pairs()
        except Exception as exc:
            # Ohne Bestand liesse sich nicht erkennen, was schon zugeordnet
            # ist -- jede Zuordnung gilt als gescheitert.
            for _book, _tolino, _series, operation in collection_ops:
                self._fail(operation, exc, fatal=True)
                # Auch ein gescheiterter Schritt ist abgeschlossen; sonst
                # bliebe der Fortschrittsbalken am Beginn der Phase stehen.
                self._advance('Fehlgeschlagen: %s' % (operation.get('label') or 'Sammlung'))
            return None

    def _plan_collection_operations(self):
        self.collection_ops = []
        for book_uuid, tolino_id, series in plan_collection_updates(
                self.series_map, self.state):
            self.collection_ops.append((
                book_uuid, tolino_id, series,
                self._add_operation(
                    "collection", "Serie in tolino: %s" % series,
                    book_uuid=book_uuid, series=series)))
        self._total += len(self.collection_ops)

    def _run_collections(self):
        if not self.collection_ops: return
        known = self._load_collection_pairs(self.collection_ops)
        revision = [None]
        # Ohne Bestand ist keine Zuordnung möglich: dann startet kein
        # Schritt -- auch kein Checkpoint.
        if known is not None:
            self._run_phase(self.collection_ops, partial(self._collection_step, known, revision))
        self.progress.emit(self._done, self._total, "Serien geprüft")

    def _collection_step(self, known, revision, item):
        book_uuid, tolino_id, series, operation = item
        current = revision[0]
        if (tolino_id, series) in known:
            self._checkpoint()  # Skip-Zweig läuft nicht durch _step().
            remember_collection(self.state, book_uuid, series)
            self._finish_operation(operation, OP_SKIPPED, reason='schon in der Cloud')
            self._advance()
            return True
        ok, new_revision = self._step(
            operation, "Serie in der Cloud: %s" % series,
            partial(self._client.add_to_collection, tolino_id, series,
                    revision=current))
        if not ok:
            # Nach einem Fehler ist die Revision nicht mehr verlaesslich.
            revision[0] = None
            self._advance()
            return False
        revision[0] = new_revision
        known.add((tolino_id, series))
        remember_collection(self.state, book_uuid, series)
        self._advance()
        return True

    def _metadata_step(self, item):
        record, operation = item
        ok, _result = self._step(
            operation,
            "Buchangaben: %s" % self._label(
                record.book_uuid, record.book_id,
                (record.fields or {}).get("title")),
            partial(self._client.update_metadata, record.tolino_id,
                    record.fields))
        if not ok:
            self._advance()
            return False
        entry = self.state.get(record.book_uuid)
        metadata = self.metadata_by_uuid.get(record.book_uuid)
        if isinstance(entry, dict) and metadata:
            entry["meta_verified_fp"] = metadata_fingerprint(metadata)
        self.updates.append((record.book_id, record.tolino_id))
        self._advance()
        return True

    def _run_uploads(self, operations):
        for (job, operation), (_same, meta_operation) in zip(
                operations, self.upload_meta_ops):
            ok, new_id = self._step(
                operation,
                "Lade hoch: %s (%s)" % (job.label(), job.format_name),
                partial(self._client.upload, job.path))
            if not ok:
                self._finish_operation(meta_operation, OP_SKIPPED,
                                       reason="Hochladen fehlgeschlagen")
                self._advance("Fehlgeschlagen: %s" % job.label())
                self._advance()
                continue
            # Die neue Cloud-Kopie startet ungelesen und ohne Sammlungen;
            # alles Kopiegebundene der ersetzten Kopie faellt weg.
            entry = reset_copy_state(dict(state_entry(self.state, job.book_uuid)))
            entry.update({"tolino_id": new_id, "calibre_id": job.book_id})
            self.state[job.book_uuid] = entry
            metadata = self.metadata_by_uuid.get(job.book_uuid)
            if metadata:
                entry['content_fp'] = content_fingerprint(metadata, job.format_name)
            self.updates.append((job.book_id, new_id))
            # Die neue Kopie hat weder den Lesestatus noch den Fortschritt
            # der ersetzten Kopie; beide Calibre-Spalten werden geleert.
            self.read_updates.append((job.book_id, None))
            self.progress_updates.append((job.book_id, None))
            # Der Upload ist nicht rueckgaengig zu machen: die neue ID muss
            # sofort im Konto stehen, nicht erst am Ende der Phase.
            self._persist_state()
            # Die ersetzte Kopie muss jetzt weg. Bricht der Lauf vor dem Ende
            # ab oder scheitert die Anmeldung im Metadaten-Schritt, bliebe sie
            # sonst ohne Verweis in tolino zurueck. Dieselbe ID ist die neue
            # Kopie und wird nicht geloescht.
            if job.old_id and str(job.old_id) != str(new_id):
                self._remove_replaced_copy(job)
            # Titel/Autor/ISBN nachziehen: tolino hat den Dateinamen als
            # Titel uebernommen, der naechste Vergleich saehe sonst einen
            # Konflikt («Autor oder ISBN weichen ab»).
            fields = (metadata_update_fields(metadata)
                      if isinstance(metadata, dict) else {})
            if fields:
                meta_ok, _verified = self._step(
                    meta_operation, "Buchangaben: %s" % job.label(),
                    partial(self._client.update_metadata, str(new_id), fields))
                if meta_ok:
                    entry["meta_verified_fp"] = metadata_fingerprint(metadata)
                    self._persist_state()
            else:
                self._checkpoint()
                self._finish_operation(meta_operation, OP_SKIPPED,
                                       reason="keine Buchangaben zu setzen")
            self._advance()
            if job.cover:
                try:
                    self._client.upload_cover(new_id, job.cover, image_suffix(job.cover))
                except Exception as exc:
                    cover_op = self._add_operation('cover', 'Buchcover: %s' % job.label(), book_uuid=job.book_uuid)
                    self._fail(cover_op, exc, fatal=True)
            self._advance("Hochgeladen: %s" % job.label())

    def run(self):
        try:
            self._client = TOKEN_VAULT.login(self.account_name)
            self._plan_operations()
            self._run_phase(self.meta_ops, self._metadata_step)
            self._run_uploads(self.upload_ops)
            self._run_deletions()
            self._run_read_marks(self.read_op, self.unread_op)
            self._plan_collection_operations()
            self._run_collections()
            self._refresh_counts()
            self.completed.emit(self.updates)
        except _SyncCancelled:
            # Nicht erreichte Operationen bleiben «nicht begonnen».
            self._refresh_counts()
            self.completed.emit(self.updates)
        except Exception as exc:
            # Nicht erreichte Schritte bleiben ausdrücklich «not_started».
            self._refresh_counts()
            message = (CANCEL_MESSAGE if str(exc) == CANCEL_MESSAGE
                       else report_error(exc, "Sync", (
                           account_secrets(self.account_name)
                           + (self._client.access
                              if self._client else None,))))
            self.failed.emit(message)
        finally:
            # Keinen Zugangstoken am fertigen Worker behalten.
            self._client = None


class _SyncCancelled(Exception):
    """Internes Abbruchsignal: kein Fehler, sondern ein regulaerer Halt."""


class LocalMetadataWorker(_CancellableWorker):
    """Read the Calibre snapshot outside the GUI thread.

    Calibre's ``new_api`` is documented as thread-safe (multiple readers,
    one writer). Only the database object and plain run values cross the
    thread boundary; widgets never do.
    """
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, database, context, state=None):
        _CancellableWorker.__init__(self)
        self.database, self.context = database, context
        self.state = state

    def run(self):
        try:
            import os, time
            _t0 = time.perf_counter()
            metadata = local_metadata(self.database, self.context)
            if os.environ.get("TOLINO_TIMING"):
                log_info("TIMING Metadaten: %.3fs (%d Buecher)"
                         % (time.perf_counter() - _t0, len(metadata)))
        except Exception as exc:
            self.failed.emit(CANCEL_MESSAGE if self.cancelled else report_error(exc, 'Bibliothek', self.context.secrets()))
            return
        if self.cancelled:
            self.failed.emit(CANCEL_MESSAGE)
            return
        self.ready.emit({'context': self.context, 'metadata': metadata, 'state': self.state})


class PrepareWorker(_CancellableWorker):
    """Netz-Teil der Vorbereitung -- bewusst NICHT im GUI-Thread.

    Der lokale Metadaten-Snapshot kommt aus `LocalMetadataWorker`; hier
    laufen nur Login, Cloud-Inventar, Lese-Status und der Vergleich. Alles
    wird unter dem beim Start erfassten Konto gespeichert.
    """
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(str)

    def __init__(self, context, metadata, state=None, lock_timeout=5,
                 database=None):
        _CancellableWorker.__init__(self)
        self.context, self.metadata = context, metadata
        self.database = database
        # Ausgangszustand des Kontos; der Worker kopiert ihn vor dem
        # Vergleich, damit nichts Unbestaetigtes in der Bibliothek landet.
        self.state, self.lock_timeout = state, lock_timeout
        self.account_name = self.context.account_name

    def _stop_requested(self):
        if not self.cancelled: return False
        self.failed.emit(CANCEL_MESSAGE)
        return True

    def _load_comparison_state(self):
        original = load_state(self.state)
        working = copy.deepcopy(original)
        return working, original

    def _load_optional(self, label, loader):
        try:
            return loader(), True
        except TolinoAuthError:
            raise
        except Exception as exc:
            log_warning('%s konnte nicht geladen werden: %s' % (label, sanitize_error(exc, self.context.secrets())))
            return None, False

    def _load_inventory(self, client):
        inventory = client.inventory()
        read_ids, read_known = self._load_optional('Lesestatus', client.read_ids)
        progress_by_id, progress_known = None, False
        if read_known:
            progress_by_id, progress_known = self._load_optional('Lesefortschritt', client.progress_by_id)
        return inventory, read_ids, read_known, progress_by_id, progress_known

    def _build_comparison(self, state, inventory, read_ids, progress_by_id):
        columns = self.context.columns
        comparison = compare_inventory(
            self.metadata, state, inventory, self.context.preferred_formats,
            read_ids=read_ids,
            read_column=bool(columns.get("read")),
            progress_by_id=progress_by_id)
        for row in comparison:
            stale_id = str(row.get("stale_cloud_id") or "").strip()
            book_uuid = str(row.get("uuid") or "").strip()
            if stale_id and book_uuid:
                entry = state.get(book_uuid)
                if isinstance(entry, dict) and str(
                        entry.get("tolino_id") or "").strip() == stale_id:
                    # Cloud-Kopie weg: Zuordnung und alle kopiegebundenen
                    # Werte dieses Kontos duerfen nicht weiter gelten -- sonst
                    # erbte eine spaeter per ISBN gefundene Kopie sie.
                    entry.pop("tolino_id", None)
                    reset_copy_state(entry)
        return comparison

    def run(self):
        """Vergleich vorbereiten, ohne Keep-alive oder UI zu blockieren."""
        client = None
        try:
            state, original_state = self._load_comparison_state()
            self.progress.emit("Verbinde mit tolino …")
            import os, time
            _timing = os.environ.get("TOLINO_TIMING")
            _t0 = time.perf_counter()
            client = TOKEN_VAULT.login(self.account_name, lock_timeout=self.lock_timeout)
            _t1 = time.perf_counter()
            if self._stop_requested(): return
            self.progress.emit("Lade Cloud-Bestand …")
            inventory, read_ids, read_known, progress_by_id, progress_known = self._load_inventory(client)
            _t2 = time.perf_counter()
            if self._stop_requested(): return
            self.progress.emit("Vergleiche Bibliothek …")
            comparison = self._build_comparison(state, inventory, read_ids, progress_by_id)
            _t3 = time.perf_counter()
            if _timing:
                from .tolino import log_info
                log_info("TIMING Vorbereitung: login %.3fs, cloud %.3fs, vergleich %.3fs, gesamt %.3fs"
                         % (_t1 - _t0, _t2 - _t1, _t3 - _t2, _t3 - _t0))
            if self._stop_requested(): return
            store_reading_state(state, comparison)
            if state != original_state:
                # Alle Vergleichsänderungen (IDs, alte Kopien, Lesewerte) in
                # EINEM Schreibvorgang sichern. Ein entferntes Konto bleibt
                # Sonderfall; ein Schreibfehler gilt nicht als «bereit».
                try:
                    stored = save_book_state(self.database, self.account_name,
                                             state, original_state)
                except Exception:
                    stored = False
                if not stored and account_by_name(self.account_name):
                    raise TolinoError(
                        "Der Zustand des Vergleichs konnte nicht gespeichert "
                        "werden.",
                        short="Der Vergleich konnte nicht gespeichert werden.",
                        detail=SETTINGS_WRITE_DETAIL)
            self.ready.emit({
                "context": self.context,
                "metadata": self.metadata,
                "state": state,
                "comparison": comparison,
                "read_status_known": read_known,
                "progress_status_known": progress_known,
                "hardware": client.hardware,
            })
        except Exception as exc:
            if self.cancelled:
                self.failed.emit(CANCEL_MESSAGE)
                return
            self.failed.emit(report_error(
                exc, "Vorbereitung",
                self.context.secrets()
                + (client.access if client else None,)))

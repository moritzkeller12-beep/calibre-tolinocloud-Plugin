"""Ablauf eines Sync-Laufs: Upload, Teilfehler, Abbruch, Lesestatus.

Der Worker wird mit einem Client-Doppel an der Netznaht ausgeführt; alles
andere (Planung, Zustand, Signale, Bericht) ist Produktivcode.
"""
import copy
from unittest.mock import patch

from .. import config
from ..errors import TolinoApiError
from ..planning import SyncJob
from ..run_context import RunContext
from ._support import (OTHER, UUID, CalibreDatabase, PreferencesCase,
                       execute_worker, real_qt_stub, ui_module_for)


class FakeClient:

    access = "acc"

    def __init__(self, fail_paths=(), upload_results=(), delete_fail=(),
                 inventory_rows=(), inventory_error=None, read_error=None,
                 on_upload=None, on_metadata=None, on_collection=None):
        self.fail_paths = set(fail_paths)
        self.upload_results = list(upload_results)
        self.delete_fail = set(delete_fail)
        self.inventory_rows = list(inventory_rows)
        self.inventory_error = inventory_error
        self.read_error = read_error
        self.on_upload = on_upload
        self.on_metadata = on_metadata
        self.on_collection = on_collection
        self.uploads = []
        self.covers = []
        self.metadata = []
        self.collections = []
        self.read_marks = []
        self.deleted = []
        self.inventory_calls = 0

    def login(self):
        return "rot"

    def upload(self, path):
        if path in self.fail_paths:
            raise TolinoApiError("Upload fehlgeschlagen", code="N03")
        self.uploads.append(path)
        if self.on_upload is not None:
            self.on_upload()
        if self.upload_results:
            return self.upload_results.pop(0)
        return "neu-%d" % len(self.uploads)

    def inventory(self):
        self.inventory_calls += 1
        if self.inventory_error is not None:
            raise self.inventory_error
        return list(self.inventory_rows)

    def upload_cover(self, deliverable_id, data, suffix=".jpg"):
        self.covers.append(deliverable_id)

    def update_metadata(self, tolino_id, fields):
        self.metadata.append((tolino_id, dict(fields)))
        if self.on_metadata is not None:
            self.on_metadata()

    def add_to_collection(self, book_id, name, revision=None):
        self.collections.append((book_id, name))
        if self.on_collection is not None:
            self.on_collection()

    def collection_pairs(self):
        return set()

    def mark_read_many(self, book_ids, finished=True):
        if self.read_error is not None:
            raise self.read_error
        self.read_marks.append((list(book_ids), finished))

    def delete(self, deliverable_id):
        self.deleted.append(deliverable_id)
        if deliverable_id in self.delete_fail:
            raise TolinoApiError("Löschen fehlgeschlagen", code="N03",
                                 detail="HTTP 400")
        return True


class WorkerCase(PreferencesCase):

    def setUp(self):
        super().setUp()
        # Der Lauf sichert seinen Zwischenstand in genau diesem Konto.
        config.save_account("A", {"refresh_token": "tok-A",
                                  "hardware_id": "hw"})
        self.ui = ui_module_for(self, qt_stub=real_qt_stub())
        self.database = CalibreDatabase()
        self.context = RunContext.from_values(
            {"account_name": "A", "preferred_formats": ["EPUB"]},
            columns={"read": True, "progress": True})

    def run_with(self, worker, client):
        with patch.object(self.ui.workers.TOKEN_VAULT, "login",
                          return_value=client):
            worker.run()

    def run_worker(self, client, jobs=(), removals=(), **kwargs):
        kwargs.setdefault("database", self.database)
        worker = self.ui.workers.SyncWorker(self.context, list(jobs),
                                            list(removals), **kwargs)
        emitted = execute_worker(worker, client, self.ui, "completed")
        return worker, emitted

    def job(self, book_id, book_uuid, path, title="Titel", old_id=None):
        return SyncJob(book_id, book_uuid, "EPUB", old_id, path, None, title)


class UploadTests(WorkerCase):


    def test_an_upload_pushes_the_local_metadata(self):
        """Nach dem Upload muss die Cloud die Calibre-Metadaten kennen.

        Sonst meldet der naechste Vergleich einen Konflikt, weil tolino den
        Dateinamen als Titel nimmt und Autor/ISBN aus der Datei stammen.
        """
        metadata = {1: {"uuid": UUID, "title": "Gut", "authors": "Ada",
                        "isbn": "9783161484100"}}
        client = FakeClient()
        worker, _emitted = self.run_worker(
            client, jobs=[self.job(1, UUID, "/gut.epub", "Gut")],
            metadata=metadata)
        self.assertEqual(
            [("neu-1", {"title": "Gut", "author": "Ada",
                         "isbn": "9783161484100"})], client.metadata)
        self.assertTrue(worker.state[UUID]["meta_verified_fp"])

    def test_an_upload_without_metadata_skips_the_step(self):
        client = FakeClient()
        worker, _emitted = self.run_worker(
            client, jobs=[self.job(1, UUID, "/gut.epub", "Gut")])
        self.assertEqual([], client.metadata)
        self.assertNotIn("meta_verified_fp", worker.state[UUID])

    def test_a_partial_failure_keeps_the_successful_upload(self):
        jobs = [self.job(1, UUID, "/gut.epub", "Gut"),
                self.job(2, OTHER, "/kaputt.epub", "Kaputt")]
        worker, emitted = self.run_worker(
            FakeClient(fail_paths={"/kaputt.epub"}), jobs=jobs)
        self.assertEqual([(1, "neu-1")], worker.updates)
        self.assertIn(UUID, worker.state)
        self.assertNotIn(OTHER, worker.state)
        self.assertEqual((1, 1), (worker.outcome["uploaded"],
                                  worker.outcome["failed"]))
        failed = next(item for item in worker.operations
                      if item["status"] == "failed")
        self.assertIn("(Code N03)", failed["error"])
        report = self.ui.common.sync_result_text(worker.outcome)
        self.assertEqual(1, report.count("(Code N03)"))
        self.assertIn("completed", emitted)
        self.assertNotIn("failed", emitted)

    def test_a_replaced_copy_is_deleted_before_the_metadata_step(self):
        """Ein Abbruch nach dem Upload darf die alte Kopie nicht verwaisen.

        Die neue ID ist gesichert; die alte Kopie muss weg, bevor der
        Metadaten-Schritt abbrechen oder an der Anmeldung scheitern kann.
        """
        state = {UUID: {"tolino_id": "alt", "calibre_id": 1}}
        metadata = {1: {"uuid": UUID, "title": "Gut", "authors": "Ada",
                        "isbn": "9783161484100"}}
        worker = self.ui.workers.SyncWorker(
            self.context,
            [self.job(1, UUID, "/gut.epub", "Gut", old_id="alt")],
            [], metadata=metadata, state=state, database=self.database)
        client = FakeClient(on_upload=worker.cancel)
        self.run_with(worker, client)
        self.assertEqual(["alt"], client.deleted)
        self.assertEqual([], client.metadata)

    def test_a_failed_state_save_keeps_the_replaced_copy(self):
        """Die alte Kopie faellt nur weg, wenn die neue ID gesichert ist."""
        state = {UUID: {"tolino_id": "alt", "calibre_id": 1}}
        metadata = {1: {"uuid": UUID, "title": "Gut", "authors": "Ada",
                        "isbn": "9783161484100"}}
        worker = self.ui.workers.SyncWorker(
            self.context,
            [self.job(1, UUID, "/gut.epub", "Gut", old_id="alt")],
            [], metadata=metadata, state=state, database=self.database)
        client = FakeClient()
        self.database.api.pref_fail = True
        emitted = execute_worker(worker, client, self.ui, "completed")
        self.assertEqual([], client.deleted)
        self.assertIn("failed", emitted)


class ReadingAndMetadataTests(WorkerCase):

    def test_a_confirmed_read_change_reaches_the_column(self):
        state = {UUID: {"tolino_id": "t1", "calibre_id": 7}}
        client = FakeClient()
        worker, _emitted = self.run_worker(
            client, state=state, read_changes=[("t1", 7, True, UUID)])
        self.assertEqual([(["t1"], True)], client.read_marks)
        self.assertEqual([(7, True)], worker.read_updates)
        self.assertTrue(worker.state[UUID]["reading"]["read"])


    def test_a_cancelled_collection_phase_keeps_the_confirmed_series(self):
        state = {UUID: {"tolino_id": "d1"}, OTHER: {"tolino_id": "d2"}}
        config.save_book_state(self.database, "A", copy.deepcopy(state), {})
        worker = self.ui.workers.SyncWorker(
            self.context, [], [],
            state=state,
            series_map={UUID: "Erste", OTHER: "Zweite"},
            database=self.database)
        client = FakeClient(on_collection=worker.cancel)
        self.run_with(worker, client)
        # Nur die bestaetigte Zuordnung ist gesichert; die offene bleibt offen.
        self.assertEqual([("d1", "Erste")], client.collections)
        stored = config.load_book_state(self.database, "A")
        self.assertEqual(["Erste"], stored[UUID]["collections"])
        self.assertEqual({"tolino_id": "d2"}, stored[OTHER])


class DeleteTests(WorkerCase):


    def test_every_rejected_deletion_reads_a_fresh_cloud_inventory(self):
        state = {UUID: {"tolino_id": "d1", "calibre_id": 1},
                 OTHER: {"tolino_id": "d2", "calibre_id": 2}}
        client = FakeClient(delete_fail={"d1", "d2"},
                            inventory_rows=[{"tolino_id": "d1"}])
        worker, _emitted = self.run_worker(
            client, state=state,
            removals=[(UUID, "d1"), (OTHER, "d2")])
        # Jede Ablehnung prueft den Bestand JETZT: d2 fehlt und ist damit
        # erledigt, d1 steht noch da.
        self.assertEqual(2, client.inventory_calls)
        self.assertEqual((1, 1), (worker.outcome["failed"],
                                  worker.outcome["skipped"]))

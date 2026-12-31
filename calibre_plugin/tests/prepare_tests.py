"""Vorbereitung des Vergleichs: Cloud-Bestand, Lesewerte und Abbruch.

Der Client ist ein Doppel an der Netznaht; Vergleich, Zustandsfuehrung und
Kontospeicherung laufen im Produktivcode.
"""

from .. import config
from ..run_context import RunContext
from ._support import (UUID, CalibreDatabase, PreferencesCase,
                       execute_worker, real_qt_stub, ui_module_for)
BOOK = {"uuid": UUID, "title": "Der Schwarm", "authors": "Frank Schätzing",
        "isbn": "9780306406157", "formats": ["EPUB"], "ignored": False}
CLOUD = {"tolino_id": "d1", "title": "Der Schwarm",
         "authors": "Frank Schätzing", "isbn": "9780306406157"}


class FakeClient:

    hardware = "hw-fake"
    access = "access"

    def __init__(self, inventory=(), inventory_error=None, read_ids=None,
                 read_error=None, progress=None, progress_error=None):
        self.inventory_rows = list(inventory)
        self.inventory_error = inventory_error
        self.read_result = set() if read_ids is None else read_ids
        self.read_error = read_error
        self.progress_result = {} if progress is None else progress
        self.progress_error = progress_error
        self.calls = []

    def inventory(self):
        self.calls.append("inventory")
        if self.inventory_error is not None:
            raise self.inventory_error
        return list(self.inventory_rows)

    def read_ids(self):
        self.calls.append("read_ids")
        if self.read_error is not None:
            raise self.read_error
        return set(self.read_result)

    def progress_by_id(self):
        self.calls.append("progress")
        if self.progress_error is not None:
            raise self.progress_error
        return dict(self.progress_result)


class PrepareCase(PreferencesCase):

    def setUp(self):
        super().setUp()
        self.ui = ui_module_for(self, qt_stub=real_qt_stub())
        self.database = CalibreDatabase()
        self.context = RunContext.from_values(
            {"account_name": "A", "preferred_formats": ["EPUB"]},
            columns={"read": True, "progress": True})

    def prepare(self, client, metadata=None, state=None, database=None):
        worker = self.ui.workers.PrepareWorker(
            self.context, {1: dict(BOOK)} if metadata is None else metadata,
            {} if state is None else state,
            database=self.database if database is None else database)
        return worker, execute_worker(worker, client, self.ui)


class ComparisonTests(PrepareCase):

    def test_the_inventory_is_stored_and_a_failed_save_is_not_ready(self):
        config.save_account("A", {"refresh_token": "tok-A"})
        state = {}
        _worker, emitted = self.prepare(FakeClient([CLOUD]), state=state)
        payload = emitted["ready"]
        self.assertEqual("d1", payload["comparison"][0]["tolino_id"])
        self.assertTrue(payload["read_status_known"])
        self.assertTrue(payload["progress_status_known"])
        self.assertEqual({}, state, "Der Aufrufer-Zustand bleibt unveraendert")
        stored = config.load_book_state(self.database, "A")
        self.assertEqual("d1", stored[UUID]["tolino_id"])
        self.assertEqual(1, stored[UUID]["calibre_id"])

        blocked = CalibreDatabase()
        blocked.api.pref_fail = True
        _worker, emitted = self.prepare(FakeClient([CLOUD]),
                                        database=blocked)
        self.assertNotIn("ready", emitted)
        self.assertIn("gespeichert", str(emitted.get("failed")))

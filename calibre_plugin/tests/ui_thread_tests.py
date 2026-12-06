"""Thread-Lebenszyklus der Oberflaeche mit einem kontrollierten Doppel.

Kein echter QThread, keine Wartezeiten: geprueft wird, wann Referenzen
gehalten und wann sie freigegeben werden.
"""
from unittest.mock import patch

from ..errors import TolinoAuthError, TolinoError
from ._support import UiCase


class WorkerDouble:

    def __init__(self):
        self.thread = None
        self.runs = 0

    def moveToThread(self, thread):
        self.thread = thread

    def run(self):
        self.runs += 1


class AuthWorkerTests(UiCase):

    def worker(self, **patches):
        module = self.ui.auth_workers
        stack = [patch.object(module, name, **values)
                 for name, values in patches.items()]
        for patcher in stack:
            patcher.start()
            self.addCleanup(patcher.stop)
        worker = module.BrowserLoginWorker("A", "alt-hw")
        events = []
        worker.completed.connect(
            lambda hardware: events.append(("completed", hardware)))
        worker.failed.connect(lambda exc: events.append(("failed", exc)))
        return worker, events

    def test_the_token_is_saved_before_completed_is_emitted(self):
        worker, events = self.worker(
            grab_live_refresh={"return_value": ("neu", "hw", 1, "acc", 99.0)},
            save_credentials={
                "side_effect": lambda *args: events.append(("saved", args))})
        worker.run()
        # Ein gemeinsamer Recorder belegt die Reihenfolge: erst speichern,
        # dann melden. Der Access-Token des Tauschs geht mit.
        self.assertEqual([("saved", ("A", "neu", "hw", 1, "acc", 99.0)),
                          ("completed", "hw")], events)

    def test_a_failed_save_is_reported_and_not_completed(self):
        for failure in ({"side_effect": OSError("Platte voll")},
                        {"return_value": False}):
            with self.subTest(failure=failure):
                worker, events = self.worker(
                    grab_live_refresh={
                        "return_value": ("neu", "hw", 1, "acc", 99.0)},
                    save_credentials=failure)
                worker.run()
                self.assertEqual("failed", events[0][0])
                self.assertNotIsInstance(events[0][1], TolinoAuthError)
                self.assertIsInstance(events[0][1], TolinoError)
                self.assertNotIn("completed",
                                 [name for name, _value in events])

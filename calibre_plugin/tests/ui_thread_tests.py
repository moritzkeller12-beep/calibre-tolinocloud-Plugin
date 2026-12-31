"""Thread-Lebenszyklus der Oberflaeche mit einem kontrollierten Doppel.

Kein echter QThread, keine Wartezeiten: geprueft wird, wann Referenzen
gehalten und wann sie freigegeben werden.
"""
import types

from unittest.mock import patch

from ..errors import TolinoAuthError, TolinoError
from ._support import UiCase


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
            save_login_credentials={
                "side_effect": lambda *args: events.append(("saved", args))})
        worker.run()
        # Ein gemeinsamer Recorder belegt die Reihenfolge: erst speichern,
        # dann melden. Der Access-Token des Tauschs geht mit; der frische
        # Login nutzt den eigenen Speicherweg fuer frische Token-Antworten.
        self.assertEqual([("saved", ("A", "neu", "hw", 1, "acc", 99.0)),
                          ("completed", "hw")], events)

    def test_a_failed_save_is_reported_and_not_completed(self):
        for failure in ({"side_effect": OSError("Platte voll")},
                        {"return_value": False}):
            with self.subTest(failure=failure):
                worker, events = self.worker(
                    grab_live_refresh={
                        "return_value": ("neu", "hw", 1, "acc", 99.0)},
                    save_login_credentials=failure)
                worker.run()
                self.assertEqual("failed", events[0][0])
                self.assertNotIsInstance(events[0][1], TolinoAuthError)
                self.assertIsInstance(events[0][1], TolinoError)
                self.assertNotIn("completed",
                                 [name for name, _value in events])


class SessionCheckWorkerTests(UiCase):

    def test_an_unexpected_error_is_reported_as_error_not_invalid(self):
        module = self.ui.auth_workers
        with patch.object(module, "check_stored_login",
                          side_effect=RuntimeError("kaputt")):
            worker = module.SessionCheckWorker(types.SimpleNamespace(
                account_name="A", secrets=lambda: ()))
            errors, invalids = [], []
            worker.error.connect(errors.append)
            worker.invalid.connect(invalids.append)
            worker.run()
        self.assertEqual(1, len(errors))
        self.assertIn("kaputt", errors[0])
        self.assertEqual([], invalids)

    def test_the_dashboard_reports_a_failed_check_without_login(self):
        seen = []
        dashboard = types.SimpleNamespace(
            _set_status=lambda text, expired=None: seen.append(text),
            _login_cleanup=lambda: None)
        # Die ungewickelte Methode testet den Status ohne echtes Qt-Fenster.
        self.ui.dashboard.SyncDashboard.login_check_failed.__wrapped__(
            dashboard, "kaputt")
        self.assertEqual(
            ["Anmeldung konnte nicht geprüft werden – bitte Verbindung prüfen."],
            seen)

    def test_the_session_check_connects_the_error_signal(self):
        module = self.ui.dashboard
        workers = []

        class Signal:
            def __init__(self):
                self.slots = []

            def connect(self, slot):
                self.slots.append(slot)

        class Worker:
            def __init__(self, _context):
                workers.append(self)
                self.valid = Signal()
                self.invalid = Signal()
                self.busy = Signal()
                self.error = Signal()

        def failed(_text):
            pass

        dashboard = types.SimpleNamespace(
            _begin_login=lambda _text: None,
            login_still_valid=lambda: None,
            login_rejected=lambda _text: None,
            login_check_busy=lambda _text: None,
            login_check_failed=failed)
        started = []
        with patch.object(module, "SessionCheckWorker", Worker), \
             patch.object(module, "QThread", lambda: object()), \
             patch.object(module, "start_worker",
                          lambda *args: started.append(args)):
            module.SyncDashboard._check_stored_login(dashboard, object())
        self.assertEqual([failed], workers[0].error.slots)
        self.assertEqual(1, len(started))
        self.assertIn(workers[0].error, started[0][5])

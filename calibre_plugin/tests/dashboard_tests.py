"""Was nach einem Sync-Lauf gesichert und dem Nutzer gemeldet wird.

Der Lauf ist vorbei (Client und Thread), geprüft werden Ergebnis-Sicherung,
Konto-Zuordnung der Spalten und die Rückmeldung je Ausgang. Worker und
Dashboard sind echte Objekte bzw. das vorhandene Dashboard-Doppel.
"""
from contextlib import contextmanager
import json
import types
from unittest.mock import patch

from .. import config
from ..library import (TOLINO_COLUMN, TOLINO_PROGRESS_COLUMN,
                      TOLINO_READ_COLUMN)
from ..run_context import RunContext
from ._support import (OTHER, UUID, CalibreDatabase, PreferencesCase,
                       break_settings, dashboard_stub,
                       real_qt_stub, ui_module_for)


class OrchestrationCase(PreferencesCase):

    def setUp(self):
        super().setUp()
        # Ein Sync-Lauf setzt gespeicherte Konten voraus; nur so kann der
        # Zustand am Ende auch geschrieben werden.
        for name in ("A", "B"):
            config.save_account(name, {"refresh_token": "tok-%s" % name})
        self.ui = ui_module_for(self, qt_stub=real_qt_stub())

    def worker(self, account="A", outcome=None, updates=((1, "neu-1"),)):
        context = RunContext.from_values(
            {"account_name": account, "preferred_formats": ["EPUB"]},
            columns={"id": True, "read": True, "progress": True})
        worker = self.ui.workers.SyncWorker(context, [], [], state={})
        worker.account_name = account
        worker.outcome = dict(outcome if outcome is not None
                              else {"uploaded": 1})
        worker.updates = list(updates)
        worker.read_updates = [(1, True)]
        worker.progress_updates = [(1, 42)]
        return worker

    def dashboard(self, worker, database, account="A", visible=None):
        dashboard = dashboard_stub()
        dashboard.account_name = account
        dashboard.worker = worker
        dashboard.gui = types.SimpleNamespace(current_db=database)
        dashboard.finished = []
        dashboard.finish_thread = lambda: dashboard.finished.append(True)
        if visible is not None:
            dashboard.isVisible = lambda: visible
        return dashboard

    def stored_ids(self, account="A", tolino_id="neu-1"):
        config.save_account(account, {"state": {
            UUID: {"tolino_id": tolino_id}}})

    def method(self, name):
        return self.ui.dashboard.SyncDashboard.__dict__[name].__get__

    def sync_completed(self, dashboard, updates):
        method = self.ui.dashboard.SyncDashboard.sync_completed
        return method.__get__(dashboard)(updates)

def full_database(fail=()):
    database = CalibreDatabase(
        {TOLINO_COLUMN: {"datatype": "text"},
         TOLINO_READ_COLUMN: {"datatype": "bool"},
         TOLINO_PROGRESS_COLUMN: {"datatype": "int"}},
        fail=set(fail), books=[1])
    database.api.values[("uuid", 1)] = UUID
    return database


class PersistTests(OrchestrationCase):

    def test_reading_columns_only_for_the_displayed_account(self):
        worker = self.worker(account="B")
        self.stored_ids("B")
        database = full_database()
        failures = self.ui.sync_results.persist_sync_result(
            self.dashboard(worker, database, account="A"), worker.updates)
        self.assertEqual([], failures)
        self.assertEqual([TOLINO_COLUMN],
                         [column for column, _values in database.api.writes])

        database = full_database()
        worker = self.worker(account="A")
        self.stored_ids("A")
        self.ui.sync_results.persist_sync_result(
            self.dashboard(worker, database), worker.updates)
        self.assertEqual([TOLINO_COLUMN, TOLINO_READ_COLUMN,
                          TOLINO_PROGRESS_COLUMN],
                         [column for column, _values in database.api.writes])

    def test_a_missing_new_api_never_clears_stored_ids(self):
        worker = self.worker()
        worker.context = RunContext.from_values(
            {"account_name": "A", "preferred_formats": ["EPUB"]},
            columns={"id": True})
        self.stored_ids()
        database = types.SimpleNamespace(
            field_metadata={TOLINO_COLUMN: {"datatype": "text"}},
            new_api=None)
        failures = self.ui.sync_results.persist_sync_result(
            self.dashboard(worker, database), worker.updates)
        self.assertEqual(["tolino-IDs"], failures)


class MirrorTests(OrchestrationCase):

    def reading_database(self):
        database = CalibreDatabase(
            {TOLINO_READ_COLUMN: {"datatype": "bool"},
             TOLINO_PROGRESS_COLUMN: {"datatype": "int"}}, books=[1, 2])
        database.api.values[("uuid", 1)] = UUID
        database.api.values[("uuid", 2)] = OTHER
        return database


    def all_columns_database(self):
        database = CalibreDatabase(
            {TOLINO_COLUMN: {"datatype": "text"},
             TOLINO_READ_COLUMN: {"datatype": "bool"},
             TOLINO_PROGRESS_COLUMN: {"datatype": "int"}}, books=[1])
        database.api.values[("uuid", 1)] = UUID
        return database

    def test_ids_and_reading_reach_the_columns_from_the_state(self):
        # Nur die ID-Spalte: der Abgleich braucht keine Lesespalte, und ein
        # zweiter Aufruf schreibt nichts.
        config.save_account("A", {"refresh_token": "tok-A", "state": {
            UUID: {"tolino_id": "d1"}}})
        database = CalibreDatabase({TOLINO_COLUMN: {"datatype": "text"}},
                                   books=[1])
        database.api.values[("uuid", 1)] = UUID
        dashboard = self.dashboard(self.worker(), database)
        self.assertEqual(1, self.ui.sync_results.mirror_account_reading(
            dashboard, "A"))
        self.assertEqual({"A": "d1"},
                         json.loads(database.api.values[(TOLINO_COLUMN, 1)]))
        self.assertEqual(0, self.ui.sync_results.mirror_account_reading(
            dashboard, "A"))
        self.assertEqual(1, len(database.api.writes))

        # Alle Spalten: ID, Lesestatus und Fortschritt kommen zusammen an.
        config.save_account("B", {"refresh_token": "tok-B", "state": {
            UUID: {"tolino_id": "d2", "reading": {
                "read": True, "progress": {"percent": 42}}}}})
        database = self.all_columns_database()
        dashboard = self.dashboard(self.worker("B"), database, account="B")
        self.ui.sync_results.mirror_account_reading(dashboard, "B")
        self.assertEqual({"B": "d2"},
                         json.loads(database.api.values[(TOLINO_COLUMN, 1)]))
        self.assertIs(True, database.api.values[(TOLINO_READ_COLUMN, 1)])
        self.assertEqual(42,
                         database.api.values[(TOLINO_PROGRESS_COLUMN, 1)])


class ReportTests(OrchestrationCase):

    @contextmanager
    def recorded(self):
        calls = {"info": [], "error": []}
        with patch("calibre_plugin.sync_results.info_dialog",
                   lambda *args, **kwargs: calls["info"].append(args)), \
                patch("calibre_plugin.sync_results.error_dialog",
                      lambda *args, **kwargs: calls["error"].append(args)):
            yield calls


    def test_a_failed_run_keeps_the_ids_of_completed_uploads(self):
        worker = self.worker(outcome={"failed": 1})
        self.stored_ids()
        database = full_database()
        dashboard = self.dashboard(worker, database)
        with self.recorded() as recorded:
            self.method("sync_failed")(dashboard)(
                "Die Verbindung ist fehlgeschlagen.")
        self.assertIn(TOLINO_COLUMN,
                      [column for column, _values in database.api.writes])
        self.assertIn("Die Verbindung ist fehlgeschlagen",
                      recorded["error"][0][2])
        self.assertTrue(dashboard.finished)


class FakeField:

    def __init__(self, value):
        self.value = value

    def text(self):
        return self.value

    def setText(self, value):
        self.value = value


class SettingsSaveTests(OrchestrationCase):


    def test_a_failed_settings_save_does_not_switch_the_account(self):
        config.save_account("A", {"refresh_token": "tok-A"}, active="A")
        config.save_account("B", {"refresh_token": "tok-B"})
        combo = types.SimpleNamespace(
            signals=[], index=1,
            blockSignals=lambda value: combo.signals.append(value),
            findData=lambda value: 0 if value == "A" else -1,
            setCurrentIndex=lambda index: setattr(combo, "index", index))
        loaded = []
        dashboard = self.dashboard_for_save(
            account_name="A", account_names=["A", "B"], login_thread=None,
            account_select=combo, _hardware_edited=False,
            values=lambda: {"account_name": "A", "hardware_id": "hw",
                            config.PREFERRED_FORMATS: ["EPUB"]},
            load_values=lambda: loaded.append(True))
        # Der echte Speicherpfad scheitert; nur `_save_visible_account`
        # bleibt hier echt, damit Wertaufbereitung und Commit geprueft sind.
        dashboard._save_visible_account = self.method(
            "_save_visible_account")(dashboard)
        break_settings(self)
        with patch.object(self.ui.dashboard, "error_dialog"):
            self.assertFalse(dashboard.switch_account("B"))
        self.assertEqual("A", dashboard.account_name)
        # Die Auswahl geht zurueck, ohne die Felder neu zu laden.
        self.assertEqual(([True, False], 0), (combo.signals, combo.index))
        self.assertEqual([], loaded)
        self.assertEqual("A", config.settings()["active_account"])

    def dashboard_for_save(self, **attrs):
        dashboard = types.SimpleNamespace(**attrs)
        dashboard._save_visible_account = lambda: attrs.get("saved", True)
        for name in ("_save_failed", "_save_settings", "close_settings",
                     "new_account", "switch_account", "_partner_selected",
                     "_restore_account_choice", "logout"):
            setattr(dashboard, name, self.method(name)(dashboard))
        return dashboard


class LoginFlowTests(OrchestrationCase):

    def dashboard(self, stored):
        opened, checked = [], []
        dashboard = types.SimpleNamespace(
            account_name="A", login_thread=None, refresh=FakeField(""),
            hardware=FakeField("hw"), formats=FakeField("EPUB"),
            status=FakeField(""),
            _selected_account=lambda: {"name": "A", "refresh_token": stored},
            _check_stored_login=checked.append,
            _start_login_window=opened.append)
        for name in ("browser_login", "_login_running", "_stored_refresh",
                     "_typed_refresh", "_effective_refresh", "values",
                     "login_still_valid", "login_rejected", "_login_cleanup",
                     "login_check_failed"):
            setattr(dashboard, name, self.method(name)(dashboard))
        dashboard.update_status = lambda: None
        return dashboard, opened, checked


    def test_a_rejected_check_opens_the_browser(self):
        dashboard, opened, _checked = self.dashboard("tok-A")
        dashboard.login_rejected("abgelehnt")
        self.assertEqual(1, len(opened))
        self.assertIn("neu anmelden", dashboard.status.value)


class ChainCase(OrchestrationCase):

    def dashboard(self, account="A"):
        database = full_database()
        dashboard = dashboard_stub(account_name=account,
                                   hardware=FakeField("hw"),
                                   refresh=FakeField(""))
        dashboard.gui = types.SimpleNamespace(current_db=database)
        dashboard.status = FakeField("")
        dashboard.progress = types.SimpleNamespace(
            setRange=lambda *args: None, setVisible=lambda *args: None,
            setValue=lambda *args: None)
        dashboard.progress_label = types.SimpleNamespace(
            setText=lambda *args: None, setVisible=lambda *args: None)
        dashboard.update_status = lambda: None
        dashboard.values = lambda: {"account_name": account,
                                    "hardware_id": "hw",
                                    config.PREFERRED_FORMATS: ["EPUB"]}
        dashboard._effective_refresh = lambda: "tok-%s" % account
        dashboard._save_visible_account = lambda *args: True
        dashboard.snapshots, dashboard.prepared = [], []
        dashboard.confirmed, dashboard.started = [], []
        dashboard._start_local_snapshot = (
            lambda *args: dashboard.snapshots.append(args))
        dashboard._start_prepare_worker = (
            lambda *args: dashboard.prepared.append(args))
        dashboard._start_sync_worker = (
            lambda *args: dashboard.started.append(args))
        def confirm(*_args, **_kwargs):
            dashboard.confirmed.append(True)
            return {"uploads": set(), "metadata": set(),
                    "read_changes": [], "cloud_deletions": []}

        dashboard._confirm_comparison = confirm
        for name in ("start_sync", "_snapshot_ready", "_prepare_ready",
                     "_finish_progress_thread", "_finish_snapshot",
                     "_finish_prepare", "_snapshot_failed", "_prepare_failed",
                     "_failed"):
            setattr(dashboard, name, self.method(name)(dashboard))
        return dashboard, database

    def context(self, account="A"):
        return RunContext.from_values(
            {"account_name": account, "hardware_id": "hw",
             "preferred_formats": ["EPUB"]})

    def payload(self, context):
        return {"context": context, "metadata": {}, "state": {},
                "comparison": [], "hardware": None}

class ChainTests(ChainCase):

    def test_the_chain_from_the_library_to_the_worker(self):
        dashboard, database = self.dashboard()
        dashboard.start_sync()
        self.assertEqual([database], [args[0] for args in dashboard.snapshots])

        dashboard._snapshot_ready(self.payload(self.context()))
        self.assertEqual(1, len(dashboard.prepared))

        dashboard._prepare_ready(self.payload(self.context()))
        self.assertEqual(1, len(dashboard.confirmed))
        self.assertEqual(1, len(dashboard.started))

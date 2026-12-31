"""Was nach einem Sync-Lauf gesichert und dem Nutzer gemeldet wird.

Der Lauf ist vorbei (Client und Thread), geprüft werden Ergebnis-Sicherung,
Konto-Zuordnung der Spalten und die Rückmeldung je Ausgang. Worker und
Dashboard sind echte Objekte bzw. das vorhandene Dashboard-Doppel.
"""
from contextlib import contextmanager
import types
from unittest.mock import patch

from .. import config
from ..identifiers import calibre_key
from ..library import (TOLINO_PROGRESS_COLUMN, TOLINO_READ_COLUMN,
                       library_scope)
from ..run_context import RunContext
from ..token_vault import TokenState
from ._support import (UUID, CalibreDatabase, PreferencesCase,
                       break_settings, dashboard_stub, make_dashboard,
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
            columns={"read": True, "progress": True})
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

    def method(self, name):
        return getattr(self.ui.dashboard.SyncDashboard, name).__get__

    def sync_completed(self, dashboard, updates):
        method = self.ui.dashboard.SyncDashboard.sync_completed
        return method.__get__(dashboard)(updates)

def full_database(fail=()):
    database = CalibreDatabase(
        {TOLINO_READ_COLUMN: {"datatype": "bool"},
         TOLINO_PROGRESS_COLUMN: {"datatype": "int"}},
        fail=set(fail), books=[1])
    database.api.values[("uuid", 1)] = UUID
    return database


class PersistTests(OrchestrationCase):

    def test_reading_columns_only_for_the_displayed_account(self):
        worker = self.worker(account="B")
        database = full_database()
        failures = self.ui.sync_results.persist_sync_result(
            self.dashboard(worker, database, account="A"), worker.updates)
        self.assertEqual([], failures)
        self.assertEqual([], database.api.writes)

        database = full_database()
        worker = self.worker(account="A")
        self.ui.sync_results.persist_sync_result(
            self.dashboard(worker, database), worker.updates)
        self.assertEqual([TOLINO_READ_COLUMN, TOLINO_PROGRESS_COLUMN],
                         [column for column, _values in database.api.writes])

    def test_a_missing_new_api_is_reported(self):
        worker = self.worker()
        worker.context = RunContext.from_values(
            {"account_name": "A", "preferred_formats": ["EPUB"]},
            columns={"read": True})
        database = types.SimpleNamespace(
            field_metadata={TOLINO_READ_COLUMN: {"datatype": "bool"}},
            new_api=None)
        failures = self.ui.sync_results.persist_sync_result(
            self.dashboard(worker, database), worker.updates)
        self.assertEqual(["Lesestatus"], failures)


class PairingSaveTests(OrchestrationCase):

    def test_a_manual_pair_is_saved_and_rolled_back_on_error(self):
        database = CalibreDatabase()
        dashboard = dashboard_stub()
        dashboard.gui = types.SimpleNamespace(current_db=database)
        context = RunContext.from_values({"account_name": "A"})
        state = {UUID: {"tolino_id": "alt", "calibre_id": 1,
                        "reading": {"read": True}}}
        config.save_book_state(database, "A", state, {})
        pair = self.method("_pair_callback")(dashboard)(context, state)
        self.assertTrue(pair(UUID, 7, "d1"))
        stored = config.load_book_state(database, "A")[UUID]
        self.assertEqual(("d1", 7, True),
                         (stored["tolino_id"], stored["calibre_id"],
                          stored["manual_pair"]))
        self.assertNotIn("reading", stored)

        state = {UUID: {"tolino_id": "d1", "calibre_id": 7,
                        "manual_pair": True}}
        with patch.object(self.ui.dashboard, "save_book_state",
                          return_value=False):
            pair = self.method("_pair_callback")(dashboard)(context, state)
            self.assertFalse(pair(UUID, 7, "d2"))
        self.assertEqual({"tolino_id": "d1", "calibre_id": 7,
                          "manual_pair": True}, state[UUID])


class IgnoreConflictSaveTests(OrchestrationCase):

    def test_an_ignored_conflict_is_saved_and_rolled_back_on_error(self):
        database = CalibreDatabase()
        dashboard = dashboard_stub()
        dashboard.gui = types.SimpleNamespace(current_db=database)
        context = RunContext.from_values({"account_name": "A"})
        state = {UUID: {"tolino_id": "d1", "calibre_id": 1}}
        ignore = self.method("_ignore_callback")(dashboard)(context, state)
        self.assertTrue(ignore(UUID, 7, "d1"))
        stored = config.load_book_state(database, "A")[UUID]
        self.assertEqual(("d1", 7, True),
                         (stored["tolino_id"], stored["calibre_id"],
                          stored["conflict_ignored"]))

        state = {UUID: {"tolino_id": "d1", "calibre_id": 7}}
        with patch.object(self.ui.dashboard, "save_book_state",
                          return_value=False):
            ignore = self.method("_ignore_callback")(dashboard)(context, state)
            self.assertFalse(ignore(UUID, 7, "d1"))
        self.assertEqual({"tolino_id": "d1", "calibre_id": 7}, state[UUID])


class MirrorTests(OrchestrationCase):

    def all_columns_database(self):
        database = CalibreDatabase(
            {TOLINO_READ_COLUMN: {"datatype": "bool"},
             TOLINO_PROGRESS_COLUMN: {"datatype": "int"}}, books=[1])
        database.api.values[("uuid", 1)] = UUID
        return database

    def test_reading_reaches_the_columns_from_the_state(self):
        # Nur die Lesespalte: der Fortschritt bleibt aussen vor, und ein
        # zweiter Aufruf schreibt nichts.
        database = CalibreDatabase({TOLINO_READ_COLUMN: {"datatype": "bool"}},
                                   books=[1])
        database.api.values[("uuid", 1)] = UUID
        config.save_book_state(database, "A", {
            UUID: {"tolino_id": "d1", "reading": {
                "read": True, "progress": {"percent": 42}}}}, {})
        dashboard = self.dashboard(self.worker(), database)
        self.assertEqual(1, self.ui.sync_results.mirror_account_reading(
            dashboard, "A"))
        self.assertIs(True, database.api.values[(TOLINO_READ_COLUMN, 1)])
        self.assertEqual(0, self.ui.sync_results.mirror_account_reading(
            dashboard, "A"))
        self.assertEqual(1, len(database.api.writes))

        # Alle Lesespalten: Lesestatus und Fortschritt kommen zusammen an.
        database = self.all_columns_database()
        config.save_book_state(database, "B", {
            UUID: {"tolino_id": "d2", "reading": {
                "read": True, "progress": {"percent": 42}}}}, {})
        dashboard = self.dashboard(self.worker("B"), database, account="B")
        self.ui.sync_results.mirror_account_reading(dashboard, "B")
        self.assertIs(True, database.api.values[(TOLINO_READ_COLUMN, 1)])
        self.assertEqual(42,
                         database.api.values[(TOLINO_PROGRESS_COLUMN, 1)])

    def test_fallback_key_with_title_in_uuid_field_reaches_the_column(self):
        import copy
        database = CalibreDatabase(
            {TOLINO_READ_COLUMN: {"datatype": "bool"}}, books=[1],
            dbpath="/tmp/bibliothek-mit-titel-im-uuid-feld")
        database.api.values[("uuid", 1)] = "Der Schwarm"
        key = calibre_key(1, library_scope(database))
        state = {key: {"tolino_id": "d1", "calibre_id": 1,
                       "reading": {"read": True}}}
        config.save_book_state(database, "A", state, {})
        copied = CalibreDatabase(
            {TOLINO_READ_COLUMN: {"datatype": "bool"}},
            dbpath=database.dbpath, books=[1])
        copied.api.prefs = copy.deepcopy(database.api.prefs)
        copied.api.values[("uuid", 1)] = "Der Schwarm"
        self.assertEqual(state, config.load_book_state(copied, "A"))
        dashboard = self.dashboard(self.worker(), copied)
        self.assertEqual(1, self.ui.sync_results.mirror_account_reading(
            dashboard, "A"))
        self.assertIs(True, copied.api.values[(TOLINO_READ_COLUMN, 1)])

    def test_removed_id_column_is_never_written(self):
        database = CalibreDatabase(
            {"#tolino_id": {"datatype": "text"}}, books=[1])
        database.api.values[("uuid", 1)] = UUID
        config.save_book_state(database, "A", {
            UUID: {"tolino_id": "d1", "reading": {
                "read": True, "progress": {"percent": 42}}}}, {})
        dashboard = self.dashboard(self.worker(), database)
        self.assertEqual(0, self.ui.sync_results.mirror_account_reading(
            dashboard, "A"))
        self.assertEqual([], database.api.writes)


class ReportTests(OrchestrationCase):

    @contextmanager
    def recorded(self):
        calls = {"info": [], "error": []}
        with patch("calibre_plugin.sync_results.info_dialog",
                   lambda *args, **kwargs: calls["info"].append(args)), \
                patch("calibre_plugin.sync_results.error_dialog",
                      lambda *args, **kwargs: calls["error"].append(args)):
            yield calls


    def test_a_failed_run_keeps_confirmed_reading_columns(self):
        worker = self.worker(outcome={"failed": 1})
        database = full_database()
        dashboard = self.dashboard(worker, database)
        with self.recorded() as recorded:
            self.method("sync_failed")(dashboard)(
                "Die Verbindung ist fehlgeschlagen.")
        self.assertIn(TOLINO_READ_COLUMN,
                      [column for column, _values in database.api.writes])
        self.assertIn(TOLINO_PROGRESS_COLUMN,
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

    def _account_combo(self, index=1, fail_set=False):
        combo = types.SimpleNamespace(
            signals=[], index=index,
            blockSignals=lambda value: combo.signals.append(value),
            findData=lambda value: 0 if value == "A" else -1)
        if fail_set:
            combo.setCurrentIndex = lambda _index: (_ for _ in ()).throw(
                RuntimeError("Auswahl nicht verfügbar"))
        else:
            combo.setCurrentIndex = lambda value: setattr(combo, "index", value)
        return combo

    def test_a_failed_settings_save_does_not_switch_the_account(self):
        config.save_account("A", {"refresh_token": "tok-A"}, active="A")
        config.save_account("B", {"refresh_token": "tok-B"})
        combo = self._account_combo()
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
        with patch.object(self.ui.accounts, "error_dialog"):
            self.assertFalse(dashboard.switch_account("B"))
        self.assertEqual("A", dashboard.account_name)
        # Die Auswahl geht zurueck, ohne die Felder neu zu laden.
        self.assertEqual(([True, False], 0), (combo.signals, combo.index))
        self.assertEqual([], loaded)
        self.assertEqual("A", config.settings()["active_account"])

    def test_a_failed_reload_during_login_keeps_the_account_choice(self):
        combo = self._account_combo()
        loaded = []

        def fail_load():
            loaded.append(True)
            # load_values hat die Auswahl bereits auf B gestellt.
            combo.index = 1
            raise RuntimeError("Anzeige nicht verfügbar")

        dashboard = self.dashboard_for_save(
            account_name="A", account_names=["A", "B"],
            login_thread=types.SimpleNamespace(isRunning=lambda: True),
            account_select=combo, account_quick=None,
            load_values=fail_load)
        with patch.object(self.ui.accounts, "log_warning") as warning:
            self.assertFalse(dashboard.switch_account("B"))
        self.assertEqual("A", dashboard.account_name)
        self.assertEqual([True], loaded)
        self.assertEqual(([True, False], 0), (combo.signals, combo.index))
        self.assertIn("Kontoansicht", warning.call_args[0][0])

    def test_a_failed_restore_does_not_escape_switch_account(self):
        combo = self._account_combo(fail_set=True)

        def block_signals(value):
            if value:
                combo.signals.append(value)
            else:
                raise RuntimeError("Signale nicht freigegeben")

        combo.blockSignals = block_signals
        dashboard = self.dashboard_for_save(
            account_name="A", account_names=["A", "B"],
            login_thread=types.SimpleNamespace(isRunning=lambda: True),
            account_select=combo, account_quick=None,
            load_values=lambda: (_ for _ in ()).throw(
                RuntimeError("Anzeige nicht verfügbar")))
        with patch.object(self.ui.accounts, "log_warning") as warning:
            self.assertFalse(dashboard.switch_account("B"))
        self.assertEqual("A", dashboard.account_name)
        self.assertEqual(([True], 1), (combo.signals, combo.index))
        messages = [call.args[0] for call in warning.call_args_list]
        self.assertTrue(any("Kontoansicht" in message for message in messages))
        self.assertTrue(any("Kontoauswahl" in message for message in messages))

    def test_the_account_fallback_ends_with_the_next_switch(self):
        combo = types.SimpleNamespace(findData=lambda _name: 0,
                                      setCurrentIndex=lambda _index: None)
        dashboard = self.dashboard_for_save(
            account_name="A", account_names=["A"], _account_before_new="",
            account_select=combo, login_thread=None, values=lambda: {},
            load_values=lambda: None)
        # Ein abgebrochener Namensdialog legt kein Konto an und darf keinen
        # Rückfall für ein späteres Entfernen hinterlassen.
        with patch.object(self.ui.accounts, "QInputDialog",
                          types.SimpleNamespace(
                              getText=lambda *_args: ("", False))):
            dashboard.new_account()
        self.assertEqual("", dashboard._account_before_new)
        # Ein angelegtes Konto braucht den Rückfall für ein sofortiges
        # Entfernen; er bleibt deshalb nach dem Anlegen stehen.
        with patch.object(self.ui.accounts, "QInputDialog",
                          types.SimpleNamespace(
                              getText=lambda *_args: ("B", True))), \
             patch.object(self.ui.accounts, "save_account",
                          return_value=True):
            dashboard.new_account()
        self.assertEqual("A", dashboard._account_before_new)
        # Der nächste bewusste Wechsel beendet den Rückfall.
        dashboard.account_names = ["A", "B"]
        with patch.object(self.ui.accounts, "set_active_account",
                          return_value=True):
            self.assertTrue(dashboard.switch_account("B"))
        self.assertEqual("", dashboard._account_before_new)

    def dashboard_for_save(self, **attrs):
        dashboard = types.SimpleNamespace(**attrs)
        dashboard._save_visible_account = lambda: attrs.get("saved", True)
        for name in ("_save_failed", "_save_settings", "close_settings",
                     "new_account", "switch_account", "_partner_selected",
                     "_restore_account_choice", "logout"):
            setattr(dashboard, name, self.method(name)(dashboard))
        return dashboard


class RemoveAccountTests(OrchestrationCase):

    def test_remove_account_cleans_the_library_state_by_account_id(self):
        config.save_account("A", {"refresh_token": "tok-A"}, active="A")
        config.save_account("B", {"refresh_token": "tok-B"})
        database = CalibreDatabase()
        old_key = config.account_state_key("A")
        config.save_book_state(database, "A", {"b1": {"tolino_id": "d1"}}, {})
        dashboard = dashboard_stub(
            account_names=["A", "B"], account_name="A",
            gui=types.SimpleNamespace(current_db=database),
            load_values=lambda: None)
        dashboard._account_before_new = ""
        with patch.object(self.ui.accounts, "_ask", return_value=True):
            self.method("remove_account")(dashboard)()
        self.assertNotIn("A", [item["name"] for item in config.settings()["accounts"]])
        self.assertNotIn(old_key, config.read_book_states(database))


class LoginFlowTests(OrchestrationCase):

    def dashboard(self, stored):
        opened, checked = [], []
        dashboard = make_dashboard(self)
        dashboard.account_name = "A"
        dashboard._check_stored_login = checked.append
        dashboard._start_login_window = opened.append
        if stored is not None:
            dashboard._token_state = lambda: TokenState(has_token=bool(stored))
        return dashboard, opened, checked

    def test_a_rejected_check_opens_the_browser(self):
        dashboard, opened, _checked = self.dashboard("tok-A")
        dashboard.login_rejected("abgelehnt")
        self.assertEqual(1, len(opened))
        self.assertIn("neu anmelden", dashboard.status.text())
        dashboard.close()

    def test_an_expired_token_opens_the_browser_without_a_check(self):
        dashboard, opened, checked = self.dashboard("tok-A")
        dashboard._token_state = lambda: TokenState(has_token=True,
                                                    expired=True)
        dashboard.browser_login()
        self.assertEqual(1, len(opened))
        self.assertEqual([], checked)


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
        dashboard._typed_refresh = lambda: ""
        dashboard._token_state = lambda: TokenState(has_token=True)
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
                     "_pair_callback", "_ignore_callback",
                     "_finish_progress_thread",
                     "_finish_snapshot", "_finish_prepare",
                     "_snapshot_failed", "_prepare_failed", "_failed"):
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

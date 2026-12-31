"""Was der Nutzer in der Oberflaeche ausloest: Spalten, Auswahl, Markierung.

Alle Tests laufen mit echtem PyQt6 (offscreen); Doppel gibt es nur fuer
modale Dialoge und die Calibre-Datenbankgrenze.
"""
import copy
import os
import shutil
import tempfile
import time
import types
import unittest
from unittest.mock import mock_open, patch

from ..comparison import compare_inventory
from ..library import (COLUMN_PURPOSES, TOLINO_IGNORE_COLUMN,
                       TOLINO_READ_COLUMN)
from ._support import (OTHER, RecordingMenu, UUID, SyncThread, UiCase,
                       make_dashboard)


class RealDialogThreadTests(unittest.TestCase):

    def test_real_thread_download_failure_restores_both_dialogs(self):
        from ._support import real_thread_dialogs

        class FailingClient:
            def download(self, _book_id):
                raise RuntimeError("Netzfehler")

        with real_thread_dialogs() as env:
            files, errors = [], []
            env.downloads.QFileDialog = types.SimpleNamespace(
                getSaveFileName=lambda *args: files.append(args)
                or ("/tmp/e2e.epub", ""))
            env.downloads.error_dialog = lambda *args, **kwargs: errors.append(args)

            def wait_for(count, thread):
                deadline = time.monotonic() + 3
                while len(errors) < count and time.monotonic() < deadline:
                    env.app.processEvents()
                    time.sleep(0.01)
                env.app.processEvents()
                if thread is not None:
                    self.assertTrue(thread.wait(2000))

            dialog = env.dialogs.InventoryDialog(comparison_rows(read_ids=set()))
            dialog.table.selectRow(0)
            dialog.downloads.client = FailingClient()
            dialog.download_selected()
            wait_for(1, dialog.downloads.thread)
            self.assertEqual(1, len(files))
            self.assertIsNone(dialog.downloads.thread)
            self.assertIsNone(dialog.downloads.client)
            self.assertTrue(dialog.table.isEnabled())

            rows = compare_inventory(
                {}, {}, [{"tolino_id": "d2", "title": "Nur in tolino",
                          "authors": "B", "isbn": ""}], ["EPUB"],
                read_ids=set())
            parent = env.dialogs.InventoryDialog(rows)
            solver = env.dialogs.ProblemDialog(parent.rows, parent=parent)
            row = next(row for row in parent.rows
                       if row.get("tolino_id") == "d2")
            button = next(button for button in solver.findChildren(
                env.QtWidgets.QPushButton)
                if button.text() == "Buch herunterladen …")
            parent.downloads.client = object()
            solver.downloads.client = FailingClient()
            self.assertTrue(solver.download_copy(row))
            wait_for(2, solver.downloads.thread)
            self.assertEqual(2, len(files))
            self.assertIsNone(solver.downloads.thread)
            self.assertIsNone(solver.downloads.client)
            self.assertIsNone(parent.downloads.client)
            self.assertTrue(button.isEnabled())
            self.assertEqual(2, len(errors))
            for error in errors:
                self.assertEqual("Herunterladen fehlgeschlagen", error[1])
                self.assertIn("Das Buch konnte nicht heruntergeladen werden",
                              error[2])

    def test_real_thread_download_success_writes_file_and_restores(self):
        from ._support import real_thread_dialogs

        class WorkingClient:
            def download(self, _book_id):
                return b"PK\x03\x04epub-success"

        with real_thread_dialogs() as env:
            folder = tempfile.mkdtemp(prefix="tolino-download-")
            self.addCleanup(shutil.rmtree, folder, True)
            target = os.path.join(folder, "erfolg.epub")
            infos = []
            env.downloads.QFileDialog = types.SimpleNamespace(
                getSaveFileName=lambda *args: (target, ""))
            env.downloads.info_dialog = lambda *args, **kwargs: infos.append(args)
            dialog = env.dialogs.InventoryDialog(comparison_rows(read_ids=set()))
            dialog.table.selectRow(0)
            dialog.downloads.client = WorkingClient()
            dialog.download_selected()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                env.app.processEvents()
                if not infos and os.path.exists(target):
                    thread = dialog.downloads.thread
                    if thread is None or not thread.isRunning():
                        break
                time.sleep(0.01)
            env.app.processEvents()
            self.assertEqual(1, len(infos))
            self.assertIsNone(dialog.downloads.thread)
            self.assertIsNotNone(dialog.downloads.client)
            self.assertTrue(dialog.table.isEnabled())
            with open(target, "rb") as handle:
                self.assertEqual(b"PK\x03\x04epub-success", handle.read())

            rows = compare_inventory(
                {}, {}, [{"tolino_id": "d2", "title": "Nur in tolino",
                          "authors": "B", "isbn": ""}], ["EPUB"],
                read_ids=set())
            parent = env.dialogs.InventoryDialog(rows)
            solver = env.dialogs.ProblemDialog(parent.rows, parent=parent)
            row = next(item for item in parent.rows
                       if item.get("tolino_id") == "d2")
            button = next(button for button in solver.findChildren(
                env.QtWidgets.QPushButton)
                if button.text() == "Buch herunterladen …")
            second = os.path.join(folder, "erfolg-problem.epub")
            env.downloads.QFileDialog = types.SimpleNamespace(
                getSaveFileName=lambda *args: (second, ""))
            solver.downloads.client = WorkingClient()
            self.assertTrue(solver.download_copy(row))
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                env.app.processEvents()
                if len(infos) >= 2 and os.path.exists(second):
                    thread = solver.downloads.thread
                    if thread is None or not thread.isRunning():
                        break
                time.sleep(0.01)
            env.app.processEvents()
            self.assertEqual(2, len(infos))
            self.assertIsNone(solver.downloads.thread)
            self.assertIsNotNone(solver.downloads.client)
            self.assertTrue(button.isEnabled())
            with open(second, "rb") as handle:
                self.assertEqual(b"PK\x03\x04epub-success", handle.read())


def comparison_rows(**kwargs):
    book = {"uuid": UUID, "title": "Der Schwarm",
            "authors": "Frank Schätzing", "isbn": "9780306406157",
            "formats": ["EPUB"]}
    cloud = {"tolino_id": "d1", "title": "Der Schwarm",
             "authors": "Frank Schätzing", "isbn": "9780306406157"}
    kwargs.setdefault("read_ids", {"d1"})
    return compare_inventory({1: book}, {UUID: {"tolino_id": "d1"}},
                             [cloud], ["EPUB"], **kwargs)


def click_cell(table, row, column):
    from PyQt6.QtCore import QEvent, QPointF, Qt
    from PyQt6.QtWidgets import QApplication

    table.scrollToItem(table.item(row, column))
    rect = table.visualRect(table.model().index(row, column))
    try:
        from PyQt6.QtTest import QTest
    except ImportError:
        QTest = None
    if QTest is not None:
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton,
                         pos=rect.center())
        return
    from PyQt6.QtGui import QMouseEvent

    local, global_pos = QPointF(rect.center()), QPointF(
        table.viewport().mapToGlobal(rect.center()))
    for kind, buttons in ((QEvent.Type.MouseButtonPress,
                           Qt.MouseButton.LeftButton),
                          (QEvent.Type.MouseButtonRelease,
                           Qt.MouseButton.NoButton)):
        QApplication.sendEvent(table.viewport(), QMouseEvent(
            kind, local, global_pos, Qt.MouseButton.LeftButton, buttons,
            Qt.KeyboardModifier.NoModifier))
        QApplication.processEvents()


def select_rows(table, rows):
    from PyQt6.QtCore import QItemSelectionModel
    model = table.selectionModel()
    model.clearSelection()
    flags = (QItemSelectionModel.SelectionFlag.Select
             | QItemSelectionModel.SelectionFlag.Rows)
    for row in rows:
        model.select(table.model().index(row, 0), flags)


def mark_unread(dialog):
    select_rows(dialog.table, [0])
    dialog.set_column_for_marked_rows("read", False)


def visible_texts(widget):
    """Sichtbare Beschriftungen eines Dialogs für Gruppen- und Texttests."""
    from PyQt6.QtWidgets import QLabel
    return [label.text() for label in widget.findChildren(QLabel)
            if not label.isHidden() and label.text()]


class UpdateCheckTests(UiCase):

    def test_closing_the_dashboard_stops_the_version_check(self):
        from PyQt6.QtWidgets import QLineEdit

        class Dashboard(self.ui.dashboard.SyncDashboard):
            def _build_ui(self):
                self.hardware = QLineEdit()
                self.version_label = types.SimpleNamespace(setText=lambda _text: None)

            def load_values(self):
                pass

            def _save_visible_account(self, values=None):
                return True

        with patch.object(self.ui.dashboard, "start_call", lambda *args: None):
            dashboard = Dashboard(None)
        self.addCleanup(dashboard.deleteLater)
        thread = SyncThread()
        dashboard._call_thread = thread
        dashboard._call_worker = object()
        self.assertTrue(dashboard.close())
        self.assertTrue(thread.stopped)
        self.assertEqual(2000, thread.wait_timeout)
        self.assertIsNone(dashboard._call_thread)
        self.assertIsNone(dashboard._call_worker)


class DashboardLayoutTests(UiCase):

    def test_long_progress_text_wraps_instead_of_clipping(self):
        from PyQt6.QtWidgets import QApplication

        dashboard = make_dashboard(self)
        self.assertTrue(dashboard.status.wordWrap())
        self.assertTrue(dashboard.progress_label.wordWrap())
        dashboard.show()
        dashboard.thread = object()
        dashboard.update_status()
        dashboard.progress_changed(
            3, 5, "Synchronisierung läuft: Lade hoch: "
            + "ein sehr langer Buchtitel " * 8)
        QApplication.processEvents()
        width = dashboard.progress_label.width()
        self.assertLessEqual(
            dashboard.progress_label.heightForWidth(width),
            dashboard.progress_label.height())
        dashboard.thread = None
        dashboard.close()

    def test_dashboard_primary_action_and_settings_groups(self):
        dashboard = make_dashboard(self)
        self.assertEqual("Übertragung",
                         dashboard.settings_dialog.transfer.title())
        self.assertEqual("Konten und Anmeldung",
                         dashboard.settings_dialog.accounts.title())
        self.assertEqual("Calibre mit tolino vergleichen",
                         dashboard.primary.text())
        self.assertTrue(dashboard.primary.isDefault())
        self.assertTrue(dashboard.primary.font().bold())
        transfer_form = dashboard.settings_dialog.transfer_form
        self.assertEqual("Dateiformate", transfer_form.labelForField(
            dashboard.formats).text())
        labels = [label.text() for label in dashboard.findChildren(
            self.ui.dialogs.QLabel)]
        self.assertIn("Dateiformate", labels)
        self.assertNotIn("Upload-Formate und Konten", labels)
        self.assertFalse(dashboard.advanced_toggle.isChecked())
        self.assertTrue(dashboard.hardware.isHidden())
        self.assertTrue(dashboard.refresh.isHidden())
        self.assertTrue(dashboard.partner.isHidden())
        dashboard.advanced_toggle.setChecked(True)
        self.assertFalse(dashboard.hardware.isHidden())
        self.assertFalse(dashboard.refresh.isHidden())
        self.assertFalse(dashboard.partner.isHidden())
        dashboard.advanced_toggle.setChecked(False)
        self.assertTrue(dashboard.hardware.isHidden())
        dashboard.close()

    def test_settings_show_missing_columns_and_explain_purposes(self):
        class Database:
            field_metadata = {
                TOLINO_READ_COLUMN: {"datatype": "bool"},
                TOLINO_IGNORE_COLUMN: {"datatype": "bool"}}
            dbpath = self.id()

        dashboard = make_dashboard(self)
        dashboard.gui = types.SimpleNamespace(current_db=Database())
        dashboard._refresh_column_rows()
        self.assertFalse(dashboard.column_status["tolino_read"].isHidden())
        self.assertTrue(dashboard.column_buttons["tolino_read"].isHidden())
        self.assertTrue(dashboard.column_status["tolino_progress"].isHidden())
        self.assertFalse(
            dashboard.column_buttons["tolino_progress"].isHidden())
        self.assertFalse(dashboard.column_status["tolino_ignore"].isHidden())
        self.assertTrue(dashboard.column_buttons["tolino_ignore"].isHidden())
        labels = [label.text() for label in dashboard.settings_dialog.findChildren(
            self.ui.dialogs.QLabel)]
        self.assertIn("vorhanden", labels)
        self.assertIn("#tolino_progress anlegen …",
                      [button.text() for button in dashboard.findChildren(
                          self.ui.dialogs.QPushButton)])
        for purpose in COLUMN_PURPOSES.values():
            self.assertIn(purpose, labels)
        self.assertNotIn("#tolino_id", labels)
        dashboard.close()

    def test_first_start_columns_hint_is_dismissed(self):
        dashboard = make_dashboard(self)
        with patch("calibre_plugin.ui_dashboard_parts.columns_hint_pending",
                   return_value=True), \
                patch("calibre_plugin.ui_dashboard_parts.remember_columns_hint",
                      return_value=True) as remember:
            dashboard._refresh_columns_hint()
            self.assertFalse(dashboard.columns_hint.isHidden())
            labels = [label.text() for label in
                      dashboard.columns_hint.findChildren(
                          self.ui.dialogs.QLabel)]
            self.assertIn(
                "Calibre-Spalten sind optional. In den Einstellungen lassen "
                "sie sich einzeln anlegen und erklären ihren Zweck.", labels)
            dashboard.dismiss_columns_hint()
            self.assertTrue(dashboard.columns_hint.isHidden())
            remember.assert_called_once_with()
        dashboard.close()


class InventoryDialogTests(UiCase):

    def _dialog(self, rows=None):
        return self.ui.dialogs.InventoryDialog(
            comparison_rows() if rows is None else rows)


    def test_choice_cells_and_recommendations_select_exactly(self):
        clicked = self._dialog()
        clicked.show()
        column = clicked.ACTION_KEYS.index("read")
        click_cell(clicked.table, 0, column)
        self.assertEqual([("d1", 1, False, UUID)],
                         clicked.selected_read_changes())
        self.assertIn("Lesestatus: 1 (davon 0 gelesen, 1 ungelesen)",
                      clicked.summary.toolTip())
        self.assertEqual("Änderungen synchronisieren (1)",
                         clicked.confirm.text())

        chosen = self._dialog()
        mark_unread(chosen)
        self.assertEqual(chosen.selected_read_changes(),
                         clicked.selected_read_changes())

        click_cell(clicked.table, 0, column)
        self.assertEqual([], clicked.selected_read_changes())
        self.assertEqual("1 Buch  ·  0 Änderungen ausgewählt",
                         clicked.summary.text())
        self.assertFalse(clicked.confirm.isEnabled())

        book = {"uuid": UUID, "title": "Nur lokal", "authors": "A",
                "isbn": "", "formats": ["EPUB"]}
        dialog = self._dialog(compare_inventory({1: book}, {}, [], ["EPUB"]))
        dialog.clear_all_selection()
        self.assertEqual(
            "1 Buch  ·  0 Änderungen ausgewählt  ·  1 offener Punkt",
            dialog.summary.text())
        self.assertFalse(dialog.confirm.isEnabled())
        dialog.apply_recommended()
        self.assertEqual({1}, dialog._selected_book_ids("upload"))
        self.assertEqual("Änderungen synchronisieren (1)",
                         dialog.confirm.text())
        self.assertIn("Hochladen: 1", dialog.summary.toolTip())

    def test_long_titles_and_hints_are_elided_with_full_tooltips(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication

        row = copy.deepcopy(comparison_rows()[0])
        long_title = (
            "Ein sehr langer deutscher Buchtitel über die Reise durch die "
            "Weiten der Galaxis " * 4).strip()
        long_hint = (
            "Ein sehr langer Hinweis mit allen Einzelheiten zum Vergleich "
            "und zur Entscheidung " * 6).strip()
        row["title"] = long_title
        row["explanation"] = long_hint
        dialog = self._dialog([row])
        self.assertFalse(dialog.table.wordWrap())
        self.assertEqual(Qt.TextElideMode.ElideRight,
                         dialog.table.textElideMode())
        title_item = dialog.table.item(0, dialog.TITLE_COLUMN)
        hint_item = dialog.table.item(0, dialog.HINT_COLUMN)
        self.assertEqual(long_title, title_item.text())
        self.assertEqual(long_title, title_item.toolTip())
        self.assertEqual(long_hint, hint_item.text())
        self.assertEqual(long_hint, hint_item.toolTip())
        dialog.show()
        QApplication.processEvents()
        self.assertLessEqual(dialog.table.rowHeight(0), 40)

    def test_batch_feedback_uses_a_complete_sentence(self):
        dialog = self._dialog()
        select_rows(dialog.table, [0])
        dialog.set_column_for_marked_rows("read", False)
        self.assertEqual(
            "Lesestatus für 1 von 1 ausgewählten Büchern auf ungelesen gesetzt.",
            dialog.action_feedback.text())

    def _no_change_message(self, key, value, count):
        base = copy.deepcopy(comparison_rows(read_ids=set())[0])
        rows = []
        for index in range(count):
            row = copy.deepcopy(base)
            row["tolino_id"] = "d%d" % (index + 1)
            rows.append(row)
        dialog = self.ui.dialogs.InventoryDialog(rows)
        for row in dialog.rows:
            if key == "read":
                row["read"].chosen = bool(value)
            else:
                row[key] = bool(value)
        select_rows(dialog.table, list(range(count)))
        dialog.set_column_for_marked_rows(key, value)
        self.assertEqual("Nichts geändert",
                         self.ui.dialogs.QMessageBox.calls[-1][2])
        return self.ui.dialogs.QMessageBox.calls[-1][3]

    def test_no_change_messages_cover_every_action_and_number(self):
        expected = {
            ("upload", True): (
                "schon zum Hochladen ausgewählt oder hat keine Datei",
                "schon zum Hochladen ausgewählt oder haben keine Datei"),
            ("upload", False): (
                "schon abgewählt oder hat keine Datei",
                "schon abgewählt oder haben keine Datei"),
            ("metadata", True): (
                "schon für Buchangaben ausgewählt oder liegt nicht in tolino",
                "schon für Buchangaben ausgewählt oder liegen nicht in tolino"),
            ("metadata", False): (
                "schon für Buchangaben abgewählt oder liegt nicht in tolino",
                "schon für Buchangaben abgewählt oder liegen nicht in tolino"),
            ("read", True): (
                "schon als gelesen markiert oder liegt nicht in tolino",
                "schon als gelesen markiert oder liegen nicht in tolino"),
            ("read", False): (
                "bereits ungelesen oder liegt nicht in tolino",
                "bereits ungelesen oder liegen nicht in tolino"),
        }
        for (key, value), singular in expected.items():
            with self.subTest(key=key, value=value, count=1):
                self.assertEqual(
                    "Es wurde nichts geändert: Das ausgewählte Buch ist "
                    + singular[0] + ".",
                    self._no_change_message(key, value, 1))
            with self.subTest(key=key, value=value, count=2):
                self.assertEqual(
                    "Es wurde nichts geändert: Die ausgewählten Bücher sind "
                    + singular[1] + ".",
                    self._no_change_message(key, value, 2))

    def test_skipped_feedback_is_grammatical(self):
        local_only = {"uuid": OTHER, "title": "Nur lokal", "authors": "A",
                      "isbn": "", "formats": ["EPUB"]}
        mixed = self.ui.dialogs.InventoryDialog(compare_inventory(
            {1: {"uuid": UUID, "title": "Der Schwarm",
                 "authors": "Andere Autorin", "isbn": "9780306406157",
                 "formats": ["EPUB"]}, 2: local_only},
            {UUID: {"tolino_id": "d1"}},
            [{"tolino_id": "d1", "title": "Der Schwarm",
              "authors": "Frank Schätzing", "isbn": "9780306406157"}],
            ["EPUB"], read_ids=set()))
        select_rows(mixed.table, list(range(len(mixed.rows))))
        mixed.set_column_for_marked_rows("metadata", True)
        self.assertEqual(
            "Buchangaben für 1 von 2 ausgewählten Büchern ausgewählt; "
            "1 übersprungen.", mixed.action_feedback.text())

    def test_direct_conflict_check_saves_pairing_before_upload_and_metadata(self):
        from ..comparison import remember_manual_pair
        from ..planning import plan_metadata_updates, plan_sync
        book = {"uuid": UUID, "title": "Der Schwarm",
                "authors": "Frank Schätzing", "isbn": "9780306406157",
                "formats": ["EPUB"]}
        metadata = {1: dict(book, ignored=False)}
        cloud = {"tolino_id": "d1", "title": "Der Schwarm",
                 "authors": "Andere Person", "isbn": "9780306406157"}
        state, pairs = {}, []

        def on_pair(book_uuid, book_id, tolino_id):
            pairs.append((book_uuid, book_id, tolino_id))
            return remember_manual_pair(state, book_uuid, book_id, tolino_id)

        dialog = self.ui.dialogs.InventoryDialog(
            compare_inventory(metadata, state, [cloud], ["EPUB"],
                              read_ids=set()),
            on_pair=on_pair)
        row = dialog.rows[0]
        self.assertEqual(("review", "conflict", "d1"),
                         (row["status"], row["match_reason"], row["tolino_id"]))
        self.assertEqual({}, state)
        dialog.show()
        click_cell(dialog.table, 0, dialog.ACTION_KEYS.index("upload"))
        self.assertEqual([(UUID, 1, "d1")], pairs)
        self.assertEqual(("changed", "action", True, False),
                         (row["status"], row["group"], row["upload"],
                          row["metadata"]))
        self.assertEqual(["d1"],
                         [job.old_id for job in plan_sync(
                             metadata, state, ["EPUB"], [1])])
        dialog.hide()

        state, pairs = {}, []
        dialog = self.ui.dialogs.InventoryDialog(
            compare_inventory(metadata, state, [cloud], ["EPUB"],
                              read_ids=set()),
            on_pair=on_pair)
        dialog.show()
        click_cell(dialog.table, 0, dialog.ACTION_KEYS.index("metadata"))
        self.assertEqual([(UUID, 1, "d1")], pairs)
        row = dialog.rows[0]
        self.assertEqual(("changed", "action", False, True),
                         (row["status"], row["group"], row["upload"],
                          row["metadata"]))
        self.assertEqual("d1", state[UUID]["tolino_id"])
        self.assertEqual(["d1"], [update.tolino_id for update in
                         plan_metadata_updates(metadata, state, [], [1])])
        dialog.hide()

    def test_direct_conflict_check_rolls_back_when_pairing_fails(self):
        from PyQt6.QtCore import Qt
        book = {"uuid": UUID, "title": "Der Schwarm",
                "authors": "Frank Schätzing", "isbn": "9780306406157",
                "formats": ["EPUB"]}
        cloud = {"tolino_id": "d1", "title": "Der Schwarm",
                 "authors": "Andere Person", "isbn": "9780306406157"}
        calls = []
        dialog = self.ui.dialogs.InventoryDialog(
            compare_inventory({1: book}, {}, [cloud], ["EPUB"],
                              read_ids=set()),
            on_pair=lambda *args: calls.append(args) or False)
        dialog.show()
        row = dialog.rows[0]
        click_cell(dialog.table, 0, dialog.ACTION_KEYS.index("upload"))
        self.assertEqual([(UUID, 1, "d1")], calls)
        self.assertEqual(("review", "conflict", False, False),
                         (row["status"], row["match_reason"], row["upload"],
                          row["metadata"]))
        item = dialog.table.item(0, dialog.ACTION_KEYS.index("upload"))
        self.assertEqual(Qt.CheckState.Unchecked, item.checkState())
        self.assertEqual("Nicht gespeichert",
                         self.ui.dialogs.QMessageBox.calls[-1][2])
        dialog.hide()

    def test_lazy_rows_keep_the_stored_read_choice(self):
        """Auch beim Nachfuellen ab Zeile 400 kippt Qt keine Auswahl.

        Eine zum Loeschen markierte Cloud-Zeile zeigt ihre Aktion deaktiviert
        und ohne Haken. Ohne den Schutz in `_fill_rows` schriebe der
        itemChanged-Rueckruf dieses «leer» als Benutzerwahl zurueck.
        """
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication

        count = self.ui.dialogs.InventoryDialog.LAZY_INITIAL_ROWS + 50
        base = comparison_rows()[0]
        rows = []
        for index in range(count):
            row = copy.deepcopy(base)
            row["tolino_id"] = "d%d" % index
            rows.append(row)
        dialog = self._dialog(rows)
        last = next(row for row in dialog.rows
                    if row["tolino_id"] == "d%d" % (count - 1))
        last_index = dialog.rows.index(last)
        # Erst nach dem Aufbau markieren: die Zeile wird erst vom Timer
        # gefuellt und steht dann deaktiviert ohne Haken in der Tabelle.
        last["delete_cloud"] = True
        last["read"].chosen = True
        QApplication.processEvents()
        read_item = dialog.table.item(
            last_index, dialog.ACTION_KEYS.index("read"))
        self.assertFalse(read_item.flags() & Qt.ItemFlag.ItemIsEnabled)
        self.assertEqual(Qt.CheckState.Unchecked, read_item.checkState())
        self.assertTrue(last["read"].chosen)


class ProblemSolverTests(UiCase):

    @staticmethod
    def local_book(**extra):
        book = {"uuid": UUID, "title": "Der Schwarm",
                "authors": "Frank Schätzing", "isbn": "",
                "formats": ["EPUB"]}
        book.update(extra)
        return book

    @staticmethod
    def cloud(tolino_id="d1", **extra):
        record = {"tolino_id": tolino_id, "title": "Der Schwarm",
                  "authors": "Frank Schätzing", "isbn": ""}
        record.update(extra)
        return record

    def test_button_counts_unclear_rows_and_opens_solver(self):
        rows = compare_inventory(
            {1: self.local_book()}, {},
            [self.cloud(authors="Unbekannt")], ["EPUB"], read_ids=set())
        opened = []
        parent = self.ui.dialogs.InventoryDialog(rows)
        class Solver:
            def __init__(self, rows, on_pair=None, parent=None, on_ignore=None,
                         client_source=None):
                self.rows, self.feedback = rows, types.SimpleNamespace(
                    text=lambda: "Verbunden.")
            def exec(self):
                opened.append(True)
            def deleteLater(self):
                pass
        with patch.object(self.ui.dialogs, "ProblemDialog", Solver):
            self.assertEqual("Bücher prüfen (1)",
                             parent.solve_button.text())
            self.assertTrue(parent.solve_button.isEnabled())
            parent.solve_button.click()
        self.assertEqual([True], opened)
        self.assertEqual("Verbunden.", parent.action_feedback.text())

    def test_pairing_connects_book_and_copy_and_selects_metadata(self):
        rows = compare_inventory(
            {1: self.local_book()}, {},
            [self.cloud(authors="Unbekannt")], ["EPUB"], read_ids=set())
        pairs = []
        def on_pair(*args):
            pairs.append(args)
            return True
        parent = self.ui.dialogs.InventoryDialog(rows, on_pair=on_pair)
        local = next(row for row in parent.rows if row["book_id"] == 1)
        candidate = next(row for row in parent.rows if row["book_id"] is None)
        solver = self.ui.dialogs.ProblemDialog(
            parent.rows, on_pair=on_pair, parent=parent)
        self.assertTrue(solver.pair(local, "d1"))
        self.assertEqual([(UUID, 1, "d1")], pairs)
        self.assertEqual("d1", local["tolino_id"])
        self.assertNotIn(candidate, parent.rows)
        self.assertEqual(("changed", "action"),
                         (local["status"], local["group"]))
        self.assertTrue(local["metadata"])
        self.assertFalse(local["upload"])
        self.assertIn("«Der Schwarm» wurde der tolino-Kopie",
                      solver.feedback.text())
        self.assertIn("Unterschiedliche Buchangaben", visible_texts(solver))
        self.assertEqual(["d1"], [row["tolino_id"] for row in parent.rows])

    def test_pairing_ambiguous_title_leaves_other_copy_as_tolino_only(self):
        rows = compare_inventory(
            {1: self.local_book()}, {},
            [self.cloud("d1"), self.cloud("d2")], ["EPUB"], read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows)
        local = next(row for row in parent.rows if row["book_id"] == 1)
        self.assertEqual("ambiguous", local["match_reason"])
        self.assertEqual({"d1", "d2"}, set(local["candidate_ids"]))
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        labels = visible_texts(solver)
        self.assertIn("Bücher zuordnen", labels)
        self.assertIn("Mehrere tolino-Kopien passen.", labels)
        self.assertTrue(solver.pair(local, "d1"))
        self.assertEqual(("identical", "unchanged", False),
                         (local["status"], local["group"], local["metadata"]))
        other = next(row for row in parent.rows if row["book_id"] is None)
        self.assertEqual(("d2", "only_tolino", "tolino_only"),
                         (other["tolino_id"], other["status"], other["group"]))

    def test_ignored_book_on_tolino_is_not_unassigned_or_unclear(self):
        rows = compare_inventory(
            {1: self.local_book(ignored=True, authors="Frank Schätzing",
                                isbn="")},
            {}, [self.cloud(authors="Unbekannt", isbn="")], ["EPUB"],
            read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows, on_pair=lambda *_: True)
        self.assertEqual(1, len(parent.rows))
        row = parent.rows[0]
        self.assertEqual(("d1", "ignored", True),
                         (row["tolino_id"], row["group"], row["ignored"]))
        self.assertEqual(0, self.ui.model.open_point_count(parent.rows))
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        self.assertIn("Keine offenen Punkte.", visible_texts(solver))

    def test_other_messages_get_cards_and_actions(self):
        new_book = {"uuid": OTHER, "title": "Nur lokal", "authors": "A",
                    "isbn": "", "formats": ["EPUB"], "ignored": False}
        meta = self.local_book(isbn="9780306406157")
        changed = self.cloud(title="Der Schwarm (Roman)",
                             isbn="9780306406157")
        lonely = self.cloud("d2", title="Nur in tolino", authors="B")
        rows = compare_inventory(
            {1: meta, 2: new_book}, {UUID: {"tolino_id": "d1"}},
            [changed, lonely], ["EPUB"], read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows)
        self.assertEqual("Bücher prüfen (3)",
                         parent.solve_button.text())
        self.assertTrue(parent.solve_button.isEnabled())
        self.assertEqual("Vorschläge neu anwenden",
                         parent.recommend.text())
        self.assertEqual("Alle Aktionen zurücksetzen",
                         parent.clear_selection.text())
        self.assertEqual("Anzeigen:", parent.filter_label.text())
        self.assertEqual(
            "«Vorschläge neu anwenden» ersetzt eigene Auswahlen. "
            "«Alle Aktionen zurücksetzen» lässt gespeicherte Buchzuordnungen bestehen.",
            parent.actions_hint.text())
        self.assertTrue(parent.actions_hint.isVisibleTo(parent))
        self.assertEqual("Technische Details",
                         parent.technical_toggle.text())
        self.assertTrue(parent.confirm.isDefault())
        self.assertFalse(parent.solve_button.autoDefault())
        self.assertFalse(parent.row_actions.autoDefault())
        self.assertEqual("Änderungen synchronisieren (2)",
                         parent.confirm.text())
        changed_row = next(row for row in parent.rows if row["book_id"] == 1)
        new_row = next(row for row in parent.rows if row["book_id"] == 2)
        lonely_row = next(row for row in parent.rows if row["tolino_id"] == "d2")
        self.assertEqual("changed", changed_row["status"])
        self.assertEqual("Der Schwarm (Roman)", changed_row["remote_title"])
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        labels = visible_texts(solver)
        self.assertIn("Bücher prüfen", labels)
        self.assertIn("Zuordnungen werden sofort gespeichert. Hochladen, Buchangaben ändern und Löschen erfolgen beim Synchronisieren. Downloads starten sofort.", labels)
        self.assertNotIn("Hier ordnest du Bücher zu, prüfst Unterschiede und verwaltest weitere tolino-Kopien.", labels)
        self.assertIn("Unterschiedliche Buchangaben", labels)
        self.assertIn("Bücher hochladen", labels)
        self.assertIn("Weitere tolino-Kopien", labels)
        self.assertIn("Nur in tolino", labels)
        self.assertIn("Zurück zum Vergleich",
                      [button.text() for button in solver.findChildren(
                          self.ui.dialogs.QPushButton)])
        self.assertTrue(changed_row["metadata"])
        self.assertTrue(solver.set_metadata(changed_row, False))
        self.assertFalse(changed_row["metadata"])
        self.assertTrue(solver.set_metadata(changed_row, True))
        self.assertTrue(changed_row["metadata"])
        self.assertTrue(new_row["upload"])
        self.assertTrue(solver.set_upload(new_row, False))
        self.assertFalse(new_row["upload"])
        self.assertTrue(solver.set_upload(new_row, True))
        self.assertTrue(new_row["upload"])
        self.assertTrue(solver.toggle_delete(lonely_row))
        self.assertTrue(lonely_row.get("delete_cloud"))

    def test_tolino_only_copy_can_be_downloaded_in_dialog(self):
        rows = compare_inventory(
            {}, {}, [self.cloud("d2", title="Nur in tolino", authors="B")],
            ["EPUB"], read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows)
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        row = next(row for row in parent.rows if row.get("tolino_id") == "d2")
        labels = visible_texts(solver)
        self.assertIn("Weitere tolino-Kopien", labels)
        self.assertIn("Nur in tolino", labels)
        buttons = [button.text() for button in solver.findChildren(
            self.ui.dialogs.QPushButton)]
        self.assertIn("Buch herunterladen …", buttons)
        self.assertIn("Löschung vormerken", buttons)
        parent.downloads.client = types.SimpleNamespace(
            download=lambda book_id: b"PK" if book_id == "d2" else b"wrong")
        paths, messages, busy = [], [], []
        def run_call(_dialog, call, done, _failed):
            busy.append(solver.feedback.text())
            done(call())
        with patch.multiple(self.ui.downloads,
                QFileDialog=types.SimpleNamespace(getSaveFileName=lambda *args: paths.append(args) or ("/tmp/von-dialog.epub", "")),
                start_call=run_call,
                info_dialog=lambda *args, **kwargs: messages.append(args)), \
             patch("builtins.open", mock_open()) as opened:
            self.assertTrue(solver.download_copy(row))
        self.assertEqual(["Buch wird heruntergeladen"], busy)
        self.assertEqual(1, len(paths))
        opened.assert_called_once_with("/tmp/von-dialog.epub", "wb")
        opened().write.assert_called_once_with(b"PK")
        self.assertEqual("Buch gespeichert", messages[-1][1])

    def test_compare_window_has_only_sync_as_default_button(self):
        from PyQt6.QtWidgets import QApplication, QPushButton

        dialog = self.ui.dialogs.InventoryDialog(comparison_rows())
        dialog.show()
        QApplication.processEvents()
        cancel = next(button for button in dialog.findChildren(QPushButton)
                      if button.text() == "Schliessen")
        self.assertFalse(cancel.autoDefault())
        self.assertTrue(dialog.confirm.isDefault())
        cancel.setFocus()
        QApplication.processEvents()
        self.assertFalse(cancel.isDefault())
        self.assertTrue(dialog.confirm.isDefault())
        dialog.hide()

    def test_case_buttons_never_activate_on_enter(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication, QComboBox, QPushButton

        rows = compare_inventory(
            {1: self.local_book(authors="Niemand")}, {},
            [self.cloud(authors="Unbekannt")], ["EPUB"], read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows)
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        buttons = solver.findChildren(QPushButton)
        self.assertTrue(buttons)
        self.assertTrue(all(not button.autoDefault() and not button.isDefault()
                            for button in buttons))
        solver.show()
        QApplication.processEvents()
        combo = solver.findChild(QComboBox)
        self.assertIsNotNone(combo)
        combo.setFocus()
        QApplication.processEvents()
        local = next(row for row in parent.rows if row["book_id"] == 1)
        QTest.keyClick(combo, Qt.Key.Key_Return)
        QApplication.processEvents()
        self.assertEqual("", local["tolino_id"])
        self.assertEqual(2, len(parent.rows))
        self.assertTrue(solver.isVisible())
        solver.hide()

    def test_changed_file_gets_upload_card_without_preselection(self):
        book = self.local_book(isbn="9780306406157")
        book["format_signatures"] = {"EPUB": "neu"}
        rows = compare_inventory(
            {1: book},
            {UUID: {"tolino_id": "d1", "content_fp": "alt"}},
            [self.cloud(isbn="9780306406157")], ["EPUB"], read_ids=set())
        self.assertEqual(("changed", True),
                         (rows[0]["status"], rows[0]["file_changed"]))
        parent = self.ui.dialogs.InventoryDialog(rows)
        row = parent.rows[0]
        self.assertFalse(row["upload"])
        self.assertFalse(row["metadata"])
        parent.apply_recommended()
        self.assertFalse(row["upload"])
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        labels = visible_texts(solver)
        self.assertIn("Bücher hochladen", labels)
        self.assertIn("Die Buchdatei unterscheidet sich.", labels)
        self.assertTrue(any("Lesestatus, Lesefortschritt und Sammlungen" in text
                            for text in labels))
        self.assertIn("Hochladen auswählen",
                      [button.text() for button in solver.findChildren(
                          self.ui.dialogs.QPushButton)])
        self.assertTrue(any("Nicht ausgewählt:" in text for text in labels))
        self.assertTrue(solver.set_upload(row, True))
        self.assertTrue(row["upload"])
        self.assertTrue(solver.set_upload(row, False))
        self.assertFalse(row["upload"])

    def test_sections_show_only_cases_that_exist(self):
        rows = compare_inventory(
            {1: self.local_book()}, {},
            [self.cloud(authors="Unbekannt"),
             self.cloud("d2", title="Doppelt", authors="A"),
             self.cloud("d3", title="Doppelt", authors="A")],
            ["EPUB"], read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows)
        self.assertEqual("Bücher prüfen (3)", parent.solve_button.text())
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        labels = visible_texts(solver)
        self.assertIn("Bücher zuordnen", labels)
        self.assertIn("Keine eindeutige tolino-Kopie gefunden. Nur der Titel stimmt überein.", labels)
        self.assertIn("Weitere tolino-Kopien", labels)
        self.assertIn("«Doppelt» · 2 Kopien", labels)
        self.assertNotIn("Unterschiedliche Buchangaben", labels)
        self.assertNotIn("Bücher hochladen", labels)

    def test_button_is_disabled_when_no_points_need_a_decision(self):
        parent = self.ui.dialogs.InventoryDialog(comparison_rows())
        self.assertEqual("Bücher prüfen",
                         parent.solve_button.text())
        self.assertFalse(parent.solve_button.isEnabled())
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        self.assertIn("Keine offenen Punkte.", visible_texts(solver))

    def test_failed_pairing_changes_nothing(self):
        rows = compare_inventory(
            {1: self.local_book()}, {},
            [self.cloud(authors="Unbekannt")], ["EPUB"], read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows, on_pair=lambda *args: False)
        local = next(row for row in parent.rows if row["book_id"] == 1)
        solver = self.ui.dialogs.ProblemDialog(
            parent.rows, on_pair=parent.on_pair, parent=parent)
        self.assertFalse(solver.pair(local, "d1"))
        self.assertEqual("", local["tolino_id"])
        self.assertEqual(2, len(parent.rows))
        self.assertEqual("Nicht gespeichert",
                         self.ui.dialogs.QMessageBox.calls[-1][2])

    def test_conflict_can_take_metadata_or_upload(self):
        book = self.local_book(isbn="9780306406157")
        cloud = self.cloud(authors="Andere", isbn="9780306406157")
        rows = compare_inventory(
            {1: book}, {UUID: {"tolino_id": "d1"}}, [cloud], ["EPUB"],
            read_ids=set())
        self.assertEqual(("review", "conflict"),
                         (rows[0]["status"], rows[0]["match_reason"]))
        pairs = []
        parent = self.ui.dialogs.InventoryDialog(
            rows, on_pair=lambda *args: pairs.append(args) or True)
        solver = self.ui.dialogs.ProblemDialog(
            parent.rows, on_pair=parent.on_pair, parent=parent)
        labels = visible_texts(solver)
        self.assertIn("Die Angaben unterscheiden sich zwischen Calibre und tolino.",
                      labels)
        self.assertTrue(any("Lesestatus, Lesefortschritt und Sammlungen" in text
                            for text in labels))
        row = parent.rows[0]
        self.assertTrue(solver.apply_metadata(row))
        self.assertEqual([(UUID, 1, "d1")], pairs)
        self.assertEqual(("changed", "action", True, False),
                         (row["status"], row["group"], row["metadata"],
                          row["upload"]))

        rows = compare_inventory(
            {1: book}, {UUID: {"tolino_id": "d1"}}, [cloud], ["EPUB"],
            read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows, on_pair=lambda *args: True)
        solver = self.ui.dialogs.ProblemDialog(
            parent.rows, on_pair=parent.on_pair, parent=parent)
        row = parent.rows[0]
        self.assertTrue(solver.apply_upload(row))
        self.assertEqual(("changed", "action", False, True),
                         (row["status"], row["group"], row["metadata"],
                          row["upload"]))

    def test_conflict_can_be_ignored_and_is_not_reported_again(self):
        book = self.local_book(isbn="9780306406157")
        cloud = self.cloud(authors="Andere", isbn="9780306406157")
        rows = compare_inventory(
            {1: book}, {UUID: {"tolino_id": "d1"}}, [cloud], ["EPUB"],
            read_ids=set())
        ignored = []
        parent = self.ui.dialogs.InventoryDialog(
            rows, on_ignore=lambda *args: ignored.append(args) or True)
        solver = self.ui.dialogs.ProblemDialog(
            parent.rows, parent=parent, on_ignore=parent.on_ignore)
        row = parent.rows[0]
        self.assertEqual(("review", "conflict"),
                         (row["status"], row["match_reason"]))
        self.assertTrue(solver.ignore_conflict(row))
        self.assertEqual([(UUID, 1, "d1")], ignored)
        self.assertEqual(("identical", "unchanged", "conflict_ignored"),
                         (row["status"], row["group"], row["match_reason"]))
        self.assertIn("Keine offenen Punkte.", visible_texts(solver))
        self.assertEqual(0, self.ui.model.open_point_count(parent.rows))
        self.assertFalse(row["upload"])
        self.assertFalse(row["metadata"])

        rows = compare_inventory(
            {1: book}, {UUID: {"tolino_id": "d1", "manual_pair": True}},
            [cloud], ["EPUB"], read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(
            rows, on_ignore=lambda *args: True)
        solver = self.ui.dialogs.ProblemDialog(
            parent.rows, parent=parent, on_ignore=parent.on_ignore)
        row = parent.rows[0]
        self.assertEqual(("changed", "action", True),
                         (row["status"], row["group"], row["metadata"]))
        self.assertTrue(solver.ignore_conflict(row))
        self.assertEqual(("identical", "unchanged"),
                         (row["status"], row["group"]))
        self.assertFalse(row["metadata"])

        rows = compare_inventory(
            {1: book}, {UUID: {"tolino_id": "d1"}}, [cloud], ["EPUB"],
            read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(
            rows, on_ignore=lambda *args: False)
        solver = self.ui.dialogs.ProblemDialog(
            parent.rows, parent=parent, on_ignore=parent.on_ignore)
        row = parent.rows[0]
        self.assertFalse(solver.ignore_conflict(row))
        self.assertEqual(("review", "conflict"),
                         (row["status"], row["match_reason"]))
        self.assertEqual("Nicht gespeichert",
                         self.ui.dialogs.QMessageBox.calls[-1][2])

    def test_duplicate_titles_can_be_marked_for_deletion_and_undone(self):
        rows = compare_inventory(
            {}, {},
            [self.cloud("d1", title="Doppelt", authors="A"),
             self.cloud("d2", title="Doppelt", authors="A")], ["EPUB"],
            read_ids=set())
        self.assertEqual(["duplicate_tolino", "duplicate_tolino"],
                         [row["status"] for row in rows])
        parent = self.ui.dialogs.InventoryDialog(rows)
        self.assertEqual(2, self.ui.model.open_point_count(parent.rows))
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        first = parent.rows[0]
        self.assertTrue(solver.toggle_delete(first))
        self.assertTrue(first.get("delete_cloud"))
        self.assertEqual(1, len(parent.selected_cloud_deletions()))
        buttons = [button.text() for button in solver.findChildren(
            self.ui.dialogs.QPushButton)]
        self.assertIn("Löschung aufheben", buttons)
        self.assertTrue(solver.toggle_delete(first))
        self.assertIsNone(first.get("delete_cloud"))
        self.assertEqual([], parent.selected_cloud_deletions())


class CloudDeleteTests(UiCase):

    def test_mark_clear_hidden_outside_empty_paths_and_download(self):
        def book(uuid, title):
            return {"uuid": uuid, "title": title, "authors": "A",
                    "isbn": "", "formats": ["EPUB"]}

        cloud = [
            {"tolino_id": "d1", "title": "Erstes", "authors": "A", "isbn": ""},
            {"tolino_id": "d2", "title": "Anderer Titel", "authors": "A", "isbn": ""},
        ]
        dialog = self.ui.dialogs.InventoryDialog(compare_inventory(
            {1: book(UUID, "Erstes"), 2: book(OTHER, "Zweites")},
            {UUID: {"tolino_id": "d1"}, OTHER: {"tolino_id": "d2"}},
            cloud, ["EPUB"], read_ids=set()))
        index = {row["tolino_id"]: i for i, row in enumerate(dialog.rows)}
        dialog.group_filter.setCurrentIndex(dialog.group_filter.findData("action"))
        self.assertTrue(dialog.table.isRowHidden(index["d1"]))
        class Menu(RecordingMenu):
            choose = "Löschung vormerken"
            def exec(self, *_): return self.choose

        with patch.object(self.ui.dialogs, "QMenu", Menu):
            dialog.table.selectAll()
            self.assertIn(index["d1"],
                          [item.row() for item in
                           dialog.table.selectionModel().selectedRows()])
            dialog.choose_row_action()
            self.assertTrue(dialog.rows[index["d2"]].get("delete_cloud"))
            self.assertIsNone(dialog.rows[index["d1"]].get("delete_cloud"))
            self.assertFalse(dialog.rows[index["d2"]]["upload"])
            self.assertFalse(dialog.rows[index["d2"]]["metadata"])

            dialog.group_filter.setCurrentIndex(0)
            index = {row["tolino_id"]: i for i, row in enumerate(dialog.rows)}
            select_rows(dialog.table, [index["d2"]])
            Menu.choose = "Löschung aufheben"
            dialog.choose_row_action()
            self.assertIsNone(dialog.rows[index["d2"]].get("delete_cloud"))

        outside = self.ui.dialogs.InventoryDialog(compare_inventory(
            {1: book(UUID, "Nur lokal")}, {}, [], ["EPUB"]))
        select_rows(outside.table, [0])
        outside.delete_marked_from_cloud()
        self.assertIsNone(outside.rows[0].get("delete_cloud"))
        self.assertEqual("Nichts zu löschen",
                         self.ui.dialogs.QMessageBox.calls[-1][2])
        self.assertEqual(
            "Es wurde nichts geändert: Das ausgewählte Buch liegt nicht in "
            "tolino oder ist bereits zum Löschen vorgemerkt.",
            self.ui.dialogs.QMessageBox.calls[-1][3])

        empty = self.ui.dialogs.InventoryDialog(compare_inventory(
            {1: book(UUID, "Nur lokal")}, {}, [], ["EPUB"]))
        rebuilt = []
        empty._rebuild_table = lambda: rebuilt.append(True)
        empty.delete_marked_from_cloud()
        empty.clear_cloud_delete_for_marked_rows()
        self.assertEqual([], rebuilt)
        self.assertEqual("Aktionen für ausgewählte Bücher",
                         self.ui.dialogs.QMessageBox.calls[-1][2])

        dialog.table.selectRow(index["d1"])
        dialog_calls = []
        with patch.multiple(self.ui.downloads,
                QFileDialog=types.SimpleNamespace(getSaveFileName=lambda *_args: dialog_calls.append(_args) or ("/tmp/from-dialog.epub", "")),
                start_call=lambda _dialog, call, done, _failed: done(call()),
                info_dialog=lambda *_args, **_kwargs: None), \
             patch("builtins.open", mock_open()) as opened:
            dialog.downloads.client = types.SimpleNamespace(download=lambda book_id: b"PK" if book_id == "d1" else b"wrong")
            dialog.download_selected()
        self.assertEqual(1, len(dialog_calls))
        opened.assert_called_once_with("/tmp/from-dialog.epub", "wb")
        opened().write.assert_called_once_with(b"PK")


class DownloadBusyTests(UiCase):

    def test_no_second_file_dialog_while_a_download_is_running(self):
        from PyQt6.QtWidgets import QPushButton

        dialog = self.ui.dialogs.InventoryDialog(
            comparison_rows(read_ids=set()))
        select_rows(dialog.table, [0])
        dialog.downloads._call_thread = object()
        calls = []
        with patch.object(self.ui.downloads, "QFileDialog",
                          types.SimpleNamespace(getSaveFileName=lambda *args:
                              calls.append(args) or ("/tmp/nie.epub", ""))):
            dialog.download_selected()
        self.assertEqual([], calls)
        self.assertIsNotNone(dialog.downloads.thread)

        dialog.downloads._set_busy(True, "Buch wird heruntergeladen")
        self.assertFalse(dialog.table.isEnabled())
        self.assertFalse(dialog.row_actions.isEnabled())
        self.assertFalse(dialog.confirm.isEnabled())
        dialog.downloads._set_busy(False)
        self.assertTrue(dialog.table.isEnabled())
        self.assertTrue(dialog.row_actions.isEnabled())

        rows = compare_inventory(
            {}, {}, [{"tolino_id": "d2", "title": "Nur in tolino",
                      "authors": "B", "isbn": ""}], ["EPUB"],
            read_ids=set())
        parent = self.ui.dialogs.InventoryDialog(rows)
        solver = self.ui.dialogs.ProblemDialog(parent.rows, parent=parent)
        row = next(row for row in parent.rows if row.get("tolino_id") == "d2")
        buttons = [button for button in solver.findChildren(QPushButton)
                   if button.text() == "Buch herunterladen …"]
        self.assertEqual(1, len(buttons))
        self.assertTrue(buttons[0].isEnabled())
        solver.downloads._call_thread = object()
        with patch.object(self.ui.downloads, "QFileDialog",
                          types.SimpleNamespace(getSaveFileName=lambda *args:
                              calls.append(args) or ("/tmp/nie.epub", ""))):
            self.assertFalse(solver.download_copy(row))
        self.assertEqual([], calls)
        solver.downloads._set_busy(True, "Buch wird heruntergeladen")
        self.assertFalse(buttons[0].isEnabled())
        solver.downloads._set_busy(False)
        self.assertTrue(buttons[0].isEnabled())

    def test_summary_and_check_button_show_the_same_open_points(self):
        book = {"uuid": UUID, "title": "Der Schwarm",
                "authors": "Andere Autorin", "isbn": "9780306406157",
                "formats": ["EPUB"]}
        rows = compare_inventory(
            {1: book}, {UUID: {"tolino_id": "d1"}},
            [{"tolino_id": "d1", "title": "Der Schwarm",
              "authors": "Frank Schätzing", "isbn": "9780306406157"}],
            ["EPUB"], read_ids=set())
        dialog = self.ui.dialogs.InventoryDialog(rows)
        self.assertEqual("1 Buch  ·  0 Änderungen ausgewählt  ·  1 offener Punkt",
                         dialog.summary.text())
        self.assertIn("Hochladen: 0 · Buchangaben: 0", dialog.summary.toolTip())
        self.assertEqual("Bücher prüfen (1)", dialog.solve_button.text())
        solver = self.ui.dialogs.ProblemDialog(dialog.rows, parent=dialog)
        labels = visible_texts(solver)
        self.assertIn("Unterschiedliche Buchangaben", labels)
        self.assertIn("Die Angaben unterscheiden sich zwischen Calibre und tolino.", labels)


class DownloadTargetTests(UiCase):
    """Der gelieferte Inhalt bestimmt die Endung; der Dialog bestaetigt sie."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="download-ziel-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def download(self, answers):
        dialog = self.ui.dialogs.InventoryDialog(
            comparison_rows(read_ids=set()))
        dialog.downloads.client = types.SimpleNamespace(
            download=lambda book_id: b"%PDF-1.7" if book_id == "d1" else b"")
        select_rows(dialog.table, [0])
        calls, messages = [], []

        def choose(*args):
            calls.append(args)
            return answers[len(calls) - 1]

        with patch.object(self.ui.downloads, "QFileDialog",
                          types.SimpleNamespace(getSaveFileName=choose)), \
             patch.object(self.ui.downloads, "start_call",
                          lambda _dialog, call, done, _failed: done(call())), \
             patch.object(self.ui.downloads, "info_dialog",
                          lambda *args, **kwargs: messages.append(args)):
            dialog.download_selected()
        return calls, messages

    def test_a_pdf_is_saved_under_the_confirmed_pdf_name(self):
        source = os.path.join(self.tmp, "buch.epub")
        suggested = os.path.join(self.tmp, "buch.pdf")
        target = os.path.join(self.tmp, "gewaehlt.pdf")
        calls, messages = self.download([(source, ""), (target, "")])
        self.assertEqual(2, len(calls))
        self.assertEqual(suggested, calls[1][2])
        self.assertFalse(os.path.exists(source))
        self.assertFalse(os.path.exists(suggested))
        with open(target, "rb") as handle:
            self.assertEqual(b"%PDF-1.7", handle.read())
        self.assertEqual("Buch gespeichert", messages[-1][1])

    def test_cancelling_the_corrected_name_saves_nothing(self):
        source = os.path.join(self.tmp, "buch.epub")
        calls, messages = self.download([(source, ""), ("", "")])
        self.assertEqual(2, len(calls))
        self.assertFalse(os.path.exists(source))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "buch.pdf")))
        self.assertEqual("Nicht gespeichert", messages[-1][1])

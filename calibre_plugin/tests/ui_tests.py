"""Was der Nutzer in der Oberflaeche ausloest: Spalten, Auswahl, Markierung.

Alle Tests laufen mit echtem PyQt6 (offscreen); Doppel gibt es nur fuer
modale Dialoge und die Calibre-Datenbankgrenze.
"""
import os
import shutil
import tempfile
import types
from unittest.mock import mock_open, patch

from ..comparison import compare_inventory
from ._support import OTHER, RecordingMenu, UUID, SyncThread, UiCase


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
    dialog.set_column_for_marked_rows("read", False, "sind bereits ungelesen")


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
        self.assertEqual(1, clicked._selection_counts()["unread"])

        chosen = self._dialog()
        mark_unread(chosen)
        self.assertEqual(chosen.selected_read_changes(),
                         clicked.selected_read_changes())

        click_cell(clicked.table, 0, column)
        self.assertEqual([], clicked.selected_read_changes())
        self.assertEqual(0, clicked._selection_counts()["work"])

        book = {"uuid": UUID, "title": "Nur lokal", "authors": "A",
                "isbn": "", "formats": ["EPUB"]}
        dialog = self._dialog(compare_inventory({1: book}, {}, [], ["EPUB"]))
        dialog.clear_all_selection()
        self.assertEqual(0, dialog._selection_counts()["work"])
        dialog.apply_recommended()
        self.assertEqual({1}, dialog._selected_book_ids("upload"))
        self.assertEqual(1, dialog._selection_counts()["work"])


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
            choose = "Aus der tolino Cloud löschen …"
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
            Menu.choose = "Löschmarkierung aufheben"
            dialog.choose_row_action()
            self.assertIsNone(dialog.rows[index["d2"]].get("delete_cloud"))

        outside = self.ui.dialogs.InventoryDialog(compare_inventory(
            {1: book(UUID, "Nur lokal")}, {}, [], ["EPUB"]))
        select_rows(outside.table, [0])
        outside.delete_marked_from_cloud()
        self.assertIsNone(outside.rows[0].get("delete_cloud"))
        self.assertEqual("Nichts zu löschen",
                         self.ui.dialogs.QMessageBox.calls[-1][2])

        empty = self.ui.dialogs.InventoryDialog(compare_inventory(
            {1: book(UUID, "Nur lokal")}, {}, [], ["EPUB"]))
        rebuilt = []
        empty._rebuild_table = lambda: rebuilt.append(True)
        empty.delete_marked_from_cloud()
        empty.clear_cloud_delete_for_marked_rows()
        self.assertEqual([], rebuilt)
        self.assertEqual("Aktionen für markierte Bücher",
                         self.ui.dialogs.QMessageBox.calls[-1][2])

        dialog.table.selectRow(index["d1"])
        dialog_calls = []
        with patch.multiple(self.ui.dialogs,
                QFileDialog=types.SimpleNamespace(getSaveFileName=lambda *_args: dialog_calls.append(_args) or ("/tmp/from-dialog.epub", "")),
                start_call=lambda _dialog, call, done, _failed: done(call()),
                info_dialog=lambda *_args, **_kwargs: None), \
             patch("builtins.open", mock_open()) as opened:
            dialog._cached_client = types.SimpleNamespace(download=lambda book_id: b"PK" if book_id == "d1" else b"wrong")
            dialog.download_selected()
        self.assertEqual(1, len(dialog_calls))
        opened.assert_called_once_with("/tmp/from-dialog.epub", "wb")
        opened().write.assert_called_once_with(b"PK")


class DownloadTargetTests(UiCase):
    """Der gelieferte Inhalt bestimmt die Endung; der Dialog bestaetigt sie."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp(prefix="download-ziel-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def download(self, answers):
        dialog = self.ui.dialogs.InventoryDialog(
            comparison_rows(read_ids=set()))
        dialog._cached_client = types.SimpleNamespace(
            download=lambda book_id: b"%PDF-1.7" if book_id == "d1" else b"")
        select_rows(dialog.table, [0])
        calls, messages = [], []

        def choose(*args):
            calls.append(args)
            return answers[len(calls) - 1]

        with patch.object(self.ui.dialogs, "QFileDialog",
                          types.SimpleNamespace(getSaveFileName=choose)), \
             patch.object(self.ui.dialogs, "start_call",
                          lambda _dialog, call, done, _failed: done(call())), \
             patch.object(self.ui.dialogs, "info_dialog",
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

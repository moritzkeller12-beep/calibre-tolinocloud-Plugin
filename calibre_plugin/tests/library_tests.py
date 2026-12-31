"""Calibre-Spalten, ihre Stellvertreter und die Bibliothekszuordnung.

Geprueft wird das Verhalten, das der Nutzer sieht: welche Spalten angelegt
werden, dass ein zweiter Klick nichts doppelt anlegt, dass eine neue Spalte
erst nach dem Neustart beschrieben wird und dass Lesestatus und Fortschritt
nur in vorhandene Spalten geschrieben werden.
"""
import unittest

from ..library import (COLUMN_PURPOSES, CUSTOM_COLUMNS,
                       TOLINO_PROGRESS_COLUMN, TOLINO_READ_COLUMN,
                       column_state, create_custom_columns,
                       existing_custom_columns, update_progress_status,
                       update_read_status)
from ._support import CalibreDatabase

ALL_LABELS = [spec[0] for spec in CUSTOM_COLUMNS]


class ColumnTests(unittest.TestCase):

    def test_columns_are_created_and_written_independently(self):
        database = CalibreDatabase(dbpath=self.id())
        created = create_custom_columns(database)
        self.assertEqual(ALL_LABELS, created)
        self.assertEqual([], create_custom_columns(database))
        self.assertEqual(ALL_LABELS, database.created)
        self.assertEqual([("tolino_read", "bool"),
                          ("tolino_progress", "int"),
                          ("tolino_ignore", "bool")],
                         database.specs)
        self.assertNotIn("tolino_id", ALL_LABELS)
        self.assertEqual(set(ALL_LABELS), set(COLUMN_PURPOSES))

        database = CalibreDatabase(
            {TOLINO_READ_COLUMN: {"datatype": "bool"},
             TOLINO_PROGRESS_COLUMN: {"datatype": "int"}},
            fail={TOLINO_READ_COLUMN}, dbpath=self.id())
        with self.assertRaises(OSError):
            update_read_status(database, [(1, True)])
        self.assertEqual(1, update_progress_status(database, [(2, 42)]))
        self.assertEqual([(TOLINO_PROGRESS_COLUMN, {2: 42})],
                         database.api.writes)

    def test_existing_columns_cover_metadata_and_session_creation(self):
        database = CalibreDatabase(
            {TOLINO_READ_COLUMN: {"datatype": "bool"}}, dbpath=self.id())
        self.assertEqual({"tolino_read"}, existing_custom_columns(database))
        create_custom_columns(database, ("tolino_ignore",))
        self.assertEqual({"tolino_read", "tolino_ignore"},
                         existing_custom_columns(database))

    def test_column_state_ignores_an_unknown_id_column(self):
        database = CalibreDatabase(
            {"#tolino_id": {"datatype": "text"},
             TOLINO_READ_COLUMN: {"datatype": "bool"}}, dbpath=self.id())
        self.assertEqual({"read": True, "progress": False},
                         column_state(database))
        self.assertIn("tolino_ignore", ALL_LABELS)

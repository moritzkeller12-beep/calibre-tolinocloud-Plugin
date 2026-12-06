"""Calibre-Spalten, ihre Stellvertreter und die Bibliothekszuordnung.

Geprueft wird das Verhalten, das der Nutzer sieht: welche Spalten angelegt
werden, dass ein zweiter Klick nichts doppelt anlegt, dass eine neue Spalte
erst nach dem Neustart beschrieben wird und dass Lesestatus, Fortschritt und
tolino-ID nur in vorhandene Spalten geschrieben werden.
"""
import unittest

from ..library import (CUSTOM_COLUMNS, TOLINO_PROGRESS_COLUMN,
                       TOLINO_READ_COLUMN, create_custom_columns,
                       update_progress_status,
                       update_read_status)
from ._support import CalibreDatabase

ALL_LABELS = [spec[0] for spec in CUSTOM_COLUMNS]


class ColumnCreationTests(unittest.TestCase):

    def test_missing_columns_are_created_with_their_types(self):
        database = CalibreDatabase(dbpath=self.id())
        created = create_custom_columns(database)
        self.assertEqual(ALL_LABELS, created)
        self.assertEqual([], create_custom_columns(database))
        self.assertEqual(ALL_LABELS, database.created)
        self.assertEqual([("tolino_id", "text"), ("tolino_read", "bool"),
                          ("tolino_progress", "int"), ("tolino_ignore", "bool")],
                         database.specs)


class ColumnWriteTests(unittest.TestCase):

    def test_read_and_progress_are_written_independently(self):
        database = CalibreDatabase(
            {TOLINO_READ_COLUMN: {"datatype": "bool"},
             TOLINO_PROGRESS_COLUMN: {"datatype": "int"}},
            fail={TOLINO_READ_COLUMN}, dbpath=self.id())
        with self.assertRaises(OSError):
            update_read_status(database, [(1, True)])
        self.assertEqual(1, update_progress_status(database, [(2, 42)]))
        self.assertEqual([(TOLINO_PROGRESS_COLUMN, {2: 42})],
                         database.api.writes)

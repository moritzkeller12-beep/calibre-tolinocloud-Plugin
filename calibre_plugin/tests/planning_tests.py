"""Planung und Bestandsabgleich an ihren oeffentlichen Funktionen.

Diese Tests bilden die Entscheidungen ab, die der Nutzer im Vergleichsfenster
sieht: was hochgeladen, was gepatcht, was als Prueffall stehen bleibt und was
als identisch gilt. Die Auswahl des Nutzers wird zu echten Jobs.
"""
import os
import shutil
import tempfile
import types
import unittest

from ..comparison import (compare_inventory, remember_ignored_conflict,
                          remember_manual_pair)
from ..inventory import parse_inventory
from ..planning import (PlanCounts, local_metadata, plan_actions,
                        plan_metadata_updates, plan_sync)
from ..run_context import RunContext
from ._support import OTHER, UUID, CalibreDatabase


def book(**extra):
    metadata = {"uuid": UUID, "title": "Der Schwarm", "authors": "Frank Schätzing",
                "isbn": "9780306406157", "formats": ["EPUB"], "ignored": False}
    metadata.update(extra)
    return metadata


def cloud(**extra):
    record = {"tolino_id": "d1", "title": "Der Schwarm",
              "authors": "Frank Schätzing", "isbn": "9780306406157"}
    record.update(extra)
    return record


class PlanSyncTests(unittest.TestCase):

    def test_plan_counts_use_hochladen_in_the_progress_text(self):
        counts = PlanCounts({"meta_updates": [], "collections": 0,
                             "removals": []}, 2)
        self.assertEqual("Läuft: 2 Bücher zum Hochladen.", counts.text())

    def test_only_selected_book_with_preferred_format_is_planned(self):
        metadata = {1: book(), 2: book(title="Nur PDF", formats=["PDF"]),
                    # EPUB, aber nicht ausgewaehlt: prueft den Auswahlfilter
                    # unabhaengig vom Formatfilter.
                    3: book(uuid=OTHER, title="Nicht gewählt")}
        uploads = plan_sync(metadata, {}, ["EPUB"], upload_book_ids={1, 2})
        self.assertEqual([(1, UUID, "EPUB", None)],
                         [(item.book_id, item.book_uuid, item.format_name,
                           item.old_id) for item in uploads])


class ComparisonTests(unittest.TestCase):


    def test_isbn_10_and_13_identify_the_same_book(self):
        for local, remote in (("0306406152", "9780306406157"),
                              ("9780306406157", "0306406152")):
            with self.subTest(local=local, remote=remote):
                rows = compare_inventory(
                    {1: book(isbn=local)}, {}, [cloud(isbn=remote)], ["EPUB"])
                self.assertEqual(("d1", "isbn", "identical"),
                                 (rows[0]["tolino_id"],
                                  rows[0]["match_reason"],
                                  rows[0]["status"]))

    def test_title_only_and_ambiguous_rows_keep_their_candidates(self):
        title_only = compare_inventory(
            {1: book(authors="Niemand", isbn="")}, {},
            [cloud(authors="Unbekannt", isbn="")], ["EPUB"])
        local = next(row for row in title_only if row["book_id"] == 1)
        self.assertEqual(("title_only", ["d1"]),
                         (local["match_reason"], local["candidate_ids"]))
        remote = next(row for row in title_only if row["book_id"] is None)
        self.assertEqual(("d1", "review"),
                         (remote["tolino_id"], remote["status"]))

        ambiguous = compare_inventory(
            {1: book(isbn="")}, {},
            [cloud(tolino_id="d1", isbn=""),
             cloud(tolino_id="d2", isbn="")], ["EPUB"])
        local = next(row for row in ambiguous if row["book_id"] == 1)
        self.assertEqual(("ambiguous", ["d1", "d2"]),
                         (local["match_reason"], local["candidate_ids"]))

    def test_an_ignored_book_on_tolino_stays_assigned(self):
        metadata = {1: book(ignored=True, isbn="", authors="Frank Schätzing")}
        rows = compare_inventory(
            metadata, {}, [cloud(authors="Unbekannt", isbn="")], ["EPUB"])
        self.assertEqual(1, len(rows))
        self.assertEqual(("d1", "ignored", True),
                         (rows[0]["tolino_id"], rows[0]["group"],
                          rows[0]["ignored"]))
        self.assertEqual("Frank Schätzing", rows[0]["authors"])

    def test_a_manual_pair_turns_a_conflict_into_a_metadata_update(self):
        metadata = {1: book(authors="Andere Autorin")}
        stored = {UUID: {"tolino_id": "d1"}}
        conflict = compare_inventory(metadata, stored, [cloud()], ["EPUB"])
        self.assertEqual(("review", "conflict"),
                         (conflict[0]["status"], conflict[0]["match_reason"]))
        self.assertEqual("Frank Schätzing", conflict[0]["remote_authors"])

        state = {}
        self.assertTrue(remember_manual_pair(state, UUID, 1, "d1"))
        resolved = compare_inventory(metadata, state, [cloud()], ["EPUB"])
        self.assertEqual(("changed", "action"),
                         (resolved[0]["status"], resolved[0]["group"]))
        updates = plan_metadata_updates(metadata, state, [], {1})
        self.assertEqual("d1", updates[0].tolino_id)

    def test_an_ignored_conflict_stays_unchanged_for_that_copy(self):
        metadata = {1: book(authors="Andere Autorin")}
        state = {}
        self.assertTrue(remember_ignored_conflict(state, UUID, 1, "d1"))
        rows = compare_inventory(metadata, state, [cloud()], ["EPUB"])
        row = rows[0]
        self.assertEqual(("identical", "unchanged", "conflict_ignored"),
                         (row["status"], row["group"], row["match_reason"]))
        self.assertIn("Unterschied ignoriert", row["explanation"])
        self.assertEqual("d1", state[UUID]["tolino_id"])

        # Eine andere Cloud-Kopie beginnt wieder als offener Konflikt.
        rows = compare_inventory(
            metadata, state, [cloud(tolino_id="d2")], ["EPUB"])
        self.assertEqual(("review", "conflict"),
                         (rows[0]["status"], rows[0]["match_reason"]))


class LocalMetadataTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="metadata-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.epub = os.path.join(self.tmp, "buch.epub")
        self.pdf = os.path.join(self.tmp, "buch.pdf")
        for path in (self.epub, self.pdf):
            with open(path, "wb") as handle:
                handle.write(b"inhalt")
        self.books = {
            1: {"uuid": UUID, "title": "Der Schwarm",
                "authors": ["Frank", "Schätzing"],
                "identifiers": {"isbn": "9780306406157"},
                "formats": "EPUB, PDF", "series": "Grenzwelten",
                "#tolino_ignore": "ja", "#tolino_read": "nein"},
            2: {"uuid": "keine-uuid", "title": "Ohne UUID",
                "authors": "Autor Zwei", "isbn": 4711,
                "formats": ["PDF"]},
        }
        self.paths = {(1, "EPUB"): self.epub, (1, "PDF"): self.pdf,
                      (2, "PDF"): os.path.join(self.tmp, "fehlt.pdf")}

    def metadata(self, columns=None):
        context = RunContext.from_values(
            {"preferred_formats": ["EPUB", "PDF"]},
            columns={"read": True} if columns is None else columns,
            library_scope="abcdef123456")
        database = CalibreDatabase(books=list(self.books), metadata=self.books,
                                   paths=self.paths)
        return local_metadata(database, context)

    def test_the_snapshot_carries_formats_isbn_series_and_flags(self):
        metadata = self.metadata()
        first = metadata[1]
        self.assertEqual("Der Schwarm", first["title"])
        self.assertEqual("Frank, Schätzing", first["authors"])
        # ISBN kommt aus den identifiers, wenn das Feld selbst leer ist.
        self.assertEqual("9780306406157", first["isbn"])
        self.assertEqual(["EPUB", "PDF"], first["formats"])
        self.assertEqual("Grenzwelten", first["series"])
        self.assertTrue(first["ignored"])
        self.assertFalse(first["calibre_read"])
        self.assertEqual({"EPUB", "PDF"}, set(first["format_signatures"]))
        self.assertIn(":", first["format_signatures"]["EPUB"])

        second = metadata[2]
        self.assertTrue(second["uuid"].startswith("calibre-abcdef123456-"))
        self.assertEqual("4711", second["isbn"])
        self.assertFalse(second["ignored"])
        # Fehlende Datei: keine Signatur, aber das Buch bleibt im Snapshot.
        self.assertEqual({}, second["format_signatures"])


def selection(uploads=(), metadata=(), deletions=(), reads=()):
    return {"uploads": set(uploads), "metadata": set(metadata),
            "cloud_deletions": list(deletions), "read_changes": list(reads)}


class PlanActionsTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="plan-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, "book.epub")
        with open(self.path, "wb") as handle:
            handle.write(b"inhalt")
        self.context = types.SimpleNamespace(preferred_formats=["EPUB"])

    def plan(self, chosen, metadata, state=None, paths=None, cover=None):
        database = CalibreDatabase(
            books=[1], paths={(1, "EPUB"): self.path} if paths is None else paths,
            cover=b"\xff\xd8\xffJPEG" if cover is None else cover)
        dialog = types.SimpleNamespace(
            gui=types.SimpleNamespace(current_db=database))
        return plan_actions(dialog, self.context, metadata, state or {},
                            chosen)


    def test_an_unknown_cover_does_not_block_the_upload(self):
        result = self.plan(selection(uploads={1}), {1: book()},
                           cover=b"kein-bild")
        self.assertEqual(1, len(result["jobs"]))
        self.assertIsNone(result["jobs"][0].cover)


class InventoryParsingTests(unittest.TestCase):

    def test_only_a_complete_inventory_is_an_empty_library(self):
        # Konten ohne gekaufte Buecher liefern ``ebook: null`` neben einer
        # gefuellten Liste; ohne jede Liste bleibt ``null`` ein Defekt.
        cases = (
            ("leer", {"PublicationInventory": {"edata": []}}, [], True, []),
            ("null neben Liste", {"PublicationInventory": {
                "edata": [{"deliverableId": "d1", "title": "Gut"}],
                "ebook": None}}, ["d1"], True, []),
            ("null allein", {"PublicationInventory": {"edata": None}}, [],
             False, ["Container edata ist leer"]),
            ("fehlend", {}, [], False, None),
            ("unbekannt", {"PublicationInventory": {"unbekannt": []}}, [],
             False, None),
            ("kein Objekt", {"PublicationInventory": "kein Objekt"}, [],
             False, None),
        )
        for name, data, ids, usable, problems in cases:
            with self.subTest(name=name):
                records, reported, ok = parse_inventory(data)
                self.assertEqual(usable, ok)
                self.assertEqual(ids, [item["tolino_id"] for item in records])
                if problems is None:
                    self.assertTrue(reported)
                else:
                    self.assertEqual(problems, reported)

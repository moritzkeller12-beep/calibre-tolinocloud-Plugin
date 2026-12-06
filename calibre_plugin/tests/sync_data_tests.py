"""sync-data-Patches: Gelesen-Marken, Sammlungen und Lesefortschritt.

Reine Umformung der Cloud-Antworten -- keine Stubs nötig. Geprüft wird, was
in einem PATCH landet und was der Nutzer danach als gelesen bzw. Fortschritt
sieht.
"""
import unittest

from ..sync_data import (READ_TAG, reading_progress, tag_id_from_patch, tag_patch)


def tag(book_id, name, category, tag_id=None, op="add"):
    path = "/publications/%s/tags" % book_id
    if tag_id:
        path = "%s/%s" % (path, tag_id)
    value = {"name": name, "category": category}
    return {"op": op, "path": path, "value": value}


def bookmark(book_id, bookmark_id, modified, current=None, last=None,
             progress=None, op="add"):
    value = {"modified": modified}
    if current is not None:
        value["currentPosition"] = current
    if last is not None:
        value["lastPosition"] = last
    if progress is not None:
        value["progress"] = progress
    return {"op": op, "value": value,
            "path": "/publications/%s/bookmark/%s" % (book_id, bookmark_id)}


class TagPatchTests(unittest.TestCase):


    def test_removing_addresses_the_exact_tag(self):
        patch = tag_patch("remove", "d1", READ_TAG, "system",
                          revision=4, tag_id="tag-9")
        self.assertEqual("/publications/d1/tags/tag-9", patch["path"])
        self.assertEqual(4, patch["value"]["revision"])
        self.assertEqual("tag-9", tag_id_from_patch(patch))


class ReadingProgressTests(unittest.TestCase):

    def test_progress_comes_from_a_fraction_or_from_positions(self):
        patches = [bookmark("d1", "b1", 10, progress=0.426),
                   bookmark("d2", "b2", 10, current="12", last="300"),
                   bookmark("d3", "b3", 10, progress=150),
                   bookmark("d4", "b4", 10, progress="unbekannt")]
        progress = reading_progress(patches)
        self.assertEqual(43, progress["d1"]["percent"])
        self.assertEqual(4, progress["d2"]["percent"])
        # Ohne Prozentwert und ohne Positionen gibt es nichts anzuzeigen.
        self.assertNotIn("d3", progress)
        self.assertNotIn("d4", progress)

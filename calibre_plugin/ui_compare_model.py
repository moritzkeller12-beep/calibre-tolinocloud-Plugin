"""Vergleichsmodell: Sortierung, Aktionen, Capabilities und Zeilenlauf."""
from collections import namedtuple
from typing import NamedTuple

from .comparison import comparison_sort_key
from .matching import canonical_isbn, normalize_match_text, normalize_title


def _by_fields(*fields, fold=()):
    return lambda row: tuple((str(row.get(f) or '').casefold() if f in fold else str(row.get(f) or '') for f in fields))


_by_title = _by_fields("title", "authors", fold=("title", "authors"))
_by_authors = _by_fields("authors", "title", fold=("authors", "title"))


_by_hint = _by_fields("explanation", "title", fold=("title",))
_by_isbn = _by_fields("isbn", "title", fold=("title",))
_by_tolino_id = _by_fields("tolino_id", "title", fold=("title",))
_by_uuid = _by_fields("uuid", "title", fold=("title",))


def _by_presence(is_present):
    return lambda row: (0 if is_present(row) else 1,) + _by_title(row)


_by_calibre = _by_presence(lambda row: row.get("book_id") is not None)
_by_cloud = _by_presence(lambda row: bool(row.get("tolino_id")))


def _metadata_first(row):
    return (0 if row.get('metadata') else 1,) + comparison_sort_key(row)[2:]


def row_choice(row, key):
    """Aktuelle Auswahl einer Vergleichszeile; «read» liegt im ReadState."""
    if key == "read": return bool(getattr(row.get("read"), "chosen", False))
    return bool(row.get(key))


_read_first = _by_presence(lambda row: row_choice(row, "read"))


def _by_progress(row):
    progress = row.get("progress")
    percent = getattr(progress, 'percent', None) if getattr(progress, 'known', False) else None
    return (0 if percent is not None else 1,) + (-int(percent) if percent is not None else 0,) + _by_title(row)


class _Column(NamedTuple):
    """Eine Vergleichsspalte: Titel, Tooltip, Sortierschlüssel, technisch."""

    label: str
    tooltip: str
    sort_key: object
    technical: bool = False


_READ_COLUMN_TOOLTIP = ("Auswahl = gelesen; keine Auswahl = ungelesen. Die "
                        "Calibre-Spalte #tolino_read ist nur informativ.")
_IS_DELETED = lambda row: bool(row.get("delete_cloud"))
_CAN_DELETE = lambda row: not _IS_DELETED(row) and row_capabilities(row)["delete"]
_DELETE_CLOUD = "delete_marked_from_cloud"
_CLEAR_CLOUD = "clear_cloud_delete_for_marked_rows"
_CloudDelete = namedtuple("_CloudDelete", "label tip title empty predicate action")
_CLOUD_DELETE_SPECS = {
    _DELETE_CLOUD: _CloudDelete(
        "Löschung vormerken",
        "Merkt diese tolino-Kopie zum Löschen vor. Gelöscht wird erst mit «Änderungen synchronisieren».",
        "Nichts zu löschen",
        ("Es wurde nichts geändert: Das ausgewählte Buch liegt nicht in tolino "
         "oder ist bereits zum Löschen vorgemerkt.",
         "Es wurde nichts geändert: Die ausgewählten Bücher liegen nicht in "
         "tolino oder sind bereits zum Löschen vorgemerkt."),
        _CAN_DELETE, lambda row: row.update(delete_cloud=True, upload=False, metadata=False)),
    _CLEAR_CLOUD: _CloudDelete(
        "Löschung aufheben", "Hebt die Löschvormerkung wieder auf.",
        "Löschung aufheben",
        ("Es wurde nichts geändert: Das ausgewählte Buch ist nicht zum "
         "Löschen vorgemerkt.",
         "Es wurde nichts geändert: Die ausgewählten Bücher sind nicht zum "
         "Löschen vorgemerkt."),
        _IS_DELETED, lambda row: row.pop('delete_cloud', None)),
}


class _ActionSpec(NamedTuple):
    """Eine Auswahlspalte: Schlüssel, Titel, Tooltip, Sortierung und Texte."""

    key: str
    label: str
    tooltip: str
    sort_key: object
    feedback: tuple
    # ((Singular an, Plural an), (Singular ab, Plural ab)) für Kein-Änderung.
    empty: tuple
    # (Beschriftung auswählen, Beschriftung abwählen) für das Zeilenmenü.
    menu_labels: tuple
    # Tooltips je Auswahlzustand: select, deselect, disabled, new, replace.
    tips: dict


# EINE Quelle fuer Spalten, Auswahlschluessel und Rueckmeldungstexte.
_ACTION_SPECS = (
    _ActionSpec("upload", "Hochladen", "Buchdatei in die tolino-Kopie hochladen.",
                comparison_sort_key,
                ("Hochladen für %d von %d ausgewählten Büchern ausgewählt%s.",
                 "Hochladen für %d von %d ausgewählten Büchern abgewählt%s."),
                (("Es wurde nichts geändert: Das ausgewählte Buch ist schon zum "
                  "Hochladen ausgewählt oder hat keine Datei.",
                  "Es wurde nichts geändert: Die ausgewählten Bücher sind schon "
                  "zum Hochladen ausgewählt oder haben keine Datei."),
                 ("Es wurde nichts geändert: Das ausgewählte Buch ist schon "
                  "abgewählt oder hat keine Datei.",
                  "Es wurde nichts geändert: Die ausgewählten Bücher sind schon "
                  "abgewählt oder haben keine Datei.")),
                ("Hochladen auswählen", "Hochladen abwählen"),
                {"select": "Lädt die Calibre-Datei beim Synchronisieren in tolino hoch.",
                 "deselect": "Hebt die Auswahl für das Hochladen auf.",
                 "disabled": "Kein passendes Dateiformat vorhanden.",
                 "new": "Lädt die Calibre-Datei beim Synchronisieren als neue tolino-Kopie hoch.",
                 "replace": "Lädt die Calibre-Datei beim Synchronisieren hoch und ersetzt die tolino-Kopie. Lesestatus, Lesefortschritt und Sammlungen gehen verloren."}),
    _ActionSpec("metadata", "Buchangaben",
                "Titel, Autor und ISBN ohne Hochladen aktualisieren.",
                _metadata_first,
                ("Buchangaben für %d von %d ausgewählten Büchern ausgewählt%s.",
                 "Buchangaben für %d von %d ausgewählten Büchern abgewählt%s."),
                (("Es wurde nichts geändert: Das ausgewählte Buch ist schon für "
                  "Buchangaben ausgewählt oder liegt nicht in tolino.",
                  "Es wurde nichts geändert: Die ausgewählten Bücher sind schon "
                  "für Buchangaben ausgewählt oder liegen nicht in tolino."),
                 ("Es wurde nichts geändert: Das ausgewählte Buch ist schon für "
                  "Buchangaben abgewählt oder liegt nicht in tolino.",
                  "Es wurde nichts geändert: Die ausgewählten Bücher sind schon "
                  "für Buchangaben abgewählt oder liegen nicht in tolino.")),
                ("Buchangaben auswählen", "Buchangaben abwählen"),
                {"select": "Übernimmt Titel, Autor und ISBN beim Synchronisieren aus Calibre in die tolino-Kopie.",
                 "deselect": "Hebt die Auswahl für die Buchangaben auf.",
                 "disabled": "Kein passendes Dateiformat vorhanden."}),
    _ActionSpec("read", "Lesestatus", _READ_COLUMN_TOOLTIP, _read_first,
                ("Lesestatus für %d von %d ausgewählten Büchern auf gelesen gesetzt%s.",
                 "Lesestatus für %d von %d ausgewählten Büchern auf ungelesen gesetzt%s."),
                (("Es wurde nichts geändert: Das ausgewählte Buch ist schon als "
                  "gelesen markiert oder liegt nicht in tolino.",
                  "Es wurde nichts geändert: Die ausgewählten Bücher sind schon "
                  "als gelesen markiert oder liegen nicht in tolino."),
                 ("Es wurde nichts geändert: Das ausgewählte Buch ist bereits "
                  "ungelesen oder liegt nicht in tolino.",
                  "Es wurde nichts geändert: Die ausgewählten Bücher sind bereits "
                  "ungelesen oder liegen nicht in tolino.")),
                ("Als gelesen markieren", "Als ungelesen markieren"),
                {}),
)


ACTION_TEXT = {
    (spec.key, enabled): (spec.feedback[0 if enabled else 1],
                          spec.empty[0 if enabled else 1])
    for spec in _ACTION_SPECS for enabled in (True, False)
}


def row_capabilities(row):
    """Was darf diese Vergleichszeile? -- EINE Quelle für alle vier Stellen.

    Die Funktion beschreibt nur die technische Anwendbarkeit, nicht die
    Empfehlung: ein unsicher zugeordnetes Buch darf manuell hochgeladen
    werden, wird aber nicht vorgeschlagen. Export und Löschmarkierung sind
    keine Auswahlspalten und deshalb hier nicht enthalten.
    """
    has_book = row.get("book_id") is not None
    in_cloud = bool(row.get("tolino_id"))
    ignored = bool(row.get("ignored"))
    deleting = _IS_DELETED(row)
    usable = not ignored and not deleting
    return {
        "upload": bool(has_book and usable
                       and row.get("has_preferred_format", True)),
        "metadata": bool(has_book and in_cloud and usable),
        "read": bool(in_cloud and usable and row["read"].known),
        # Herunterladen ist auch für eine bereits vorgemerkte Kopie sinnvoll:
        # damit lässt sich die Datei vor dem Löschen noch retten.
        "download": in_cloud,
        "delete": bool(in_cloud and not ignored),
        "usable": usable,
    }


def _metadata_differs(local, remote):
    """Würde eine Buchangaben-Aktualisierung aus Calibre etwas ändern?"""
    for field in ("title", "authors"):
        value = normalize_match_text(local.get(field))
        if value and value != normalize_match_text(remote.get(field)):
            return True
    local_isbn = canonical_isbn(local.get("isbn"))
    return bool(local_isbn and local_isbn != canonical_isbn(remote.get("isbn")))


def _is_pairing_row(row):
    return (row.get("book_id") is not None and row.get("group") == "review"
            and not row.get("ignored") and not _IS_DELETED(row))


def _is_action_row(row):
    return (row.get("book_id") is not None and not row.get("ignored")
            and row.get("group") != "review" and not _IS_DELETED(row)
            and row.get("status") in ("new_in_calibre", "changed"))


class _RowScan(NamedTuple):
    """Ergebnis eines Zeilendurchlaufs; nicht angefragte Felder sind None."""

    cases: tuple
    counts: object = None
    index: object = None


def _scan_rows(rows, include_counts=False, include_index=False):
    """Ein Durchgang für Zähler, offene Fälle und optional Nachschlagetabellen.

    Der Prüfdialog braucht Paarung, Kandidatenbesitzer und Remote-Zeilen aus
    demselben Lauf; so werden `candidate_ids` und Zeilen nicht doppelt
    ausgewertet. Es gibt keinen dauerhaften Cache: jede Änderung an Zeilen
    oder Auswahl ruft die Funktion erneut auf.
    """
    rows = rows if isinstance(rows, (list, tuple)) else list(rows)
    pairing, actions = [], []
    counts = None
    if include_counts:
        counts = {"uploads": 0, "metadata": 0, "read": 0,
                  "unread": 0, "deletions": 0, "work": 0}
    claimed = set()
    remote_by_id = owner_titles = candidate_owners = None
    if include_index:
        remote_by_id, owner_titles, candidate_owners = {}, {}, {}
    for row in rows:
        if include_index:
            tolino_id = str(row.get("tolino_id") or "")
            if row.get("book_id") is None:
                if tolino_id and not _IS_DELETED(row):
                    remote_by_id[tolino_id] = row
            elif tolino_id and tolino_id not in owner_titles:
                owner_titles[tolino_id] = str(row.get("title") or "Ohne Titel")
        if _is_pairing_row(row):
            pairing.append(row)
            for item in row.get("candidate_ids") or ():
                key = str(item)
                claimed.add(key)
                if include_index:
                    candidate_owners.setdefault(key, []).append(row)
        elif _is_action_row(row):
            actions.append(row)
        if not include_counts:
            continue
        caps = row_capabilities(row)
        if caps["delete"] and _IS_DELETED(row):
            counts["deletions"] += 1
        if caps["upload"] and row.get("upload"):
            counts["uploads"] += 1
        if caps["metadata"] and row.get("metadata"):
            counts["metadata"] += 1
        if caps["read"]:
            state = row["read"]
            if state.changed:
                counts["read" if state.chosen else "unread"] += 1
    if include_counts:
        counts["work"] = sum(counts[key] for key in
                             ("uploads", "metadata", "read", "unread", "deletions"))
    duplicate_members = {}
    titleless, tolino_only, orphans = [], [], []
    for row in rows:
        tolino_id = str(row.get("tolino_id") or "")
        title = str(row.get("title") or "").strip()
        if tolino_id:
            if not title:
                titleless.append(row)
            elif not (row.get("book_id") is None and tolino_id in claimed):
                key = str(row.get("normalized_title") or normalize_title(title))
                duplicate_members.setdefault(key, []).append(row)
        if row.get("book_id") is None:
            if row.get("status") == "only_tolino" and title:
                tolino_only.append(row)
            elif row.get("status") == "review" and tolino_id not in claimed:
                orphans.append(row)
    duplicates = sorted(
        ((members[0].get("title") or "Ohne Titel", members)
         for members in duplicate_members.values() if len(members) > 1),
        key=lambda item: str(item[0]).casefold())
    others = []
    seen = set()
    for title, hint, members in (
            ("Kopien ohne Titel in tolino",
             "Lassen sich keinem Buch zuordnen.", titleless),
            ("Nur in tolino", "", tolino_only),
            ("Nicht zugeordnete Kopien",
             "Keinem Calibre-Buch zugeordnet.", orphans)):
        members = [row for row in members if id(row) not in seen]
        seen.update(id(row) for row in members)
        if members:
            others.append((title, hint, members))
    cases = (pairing, actions, duplicates, others)
    index = None
    if include_index:
        index = {"remote_by_id": remote_by_id, "owner_titles": owner_titles,
                 "candidate_owners": candidate_owners}
    return _RowScan(cases=cases, counts=counts, index=index)


def _open_case_count(cases):
    pairing, actions, duplicates, others = cases
    return (len(pairing) + len(actions)
            + sum(len(members) for _title, members in duplicates)
            + sum(len(members) for _title, _hint, members in others))


def open_point_count(rows):
    """Zahl der Entscheidungen, die «Bücher prüfen» zeigt."""
    return _open_case_count(_scan_rows(rows).cases)


DOWNLOAD_LABEL = "Buch herunterladen …"
PAIR_LABEL = "Buch zuordnen"
IGNORE_LABEL = "Unterschied ignorieren"
PAIR_TIP = ("Ordnet dieses Calibre-Buch der gewählten tolino-Kopie zu. "
            "Die Zuordnung wird sofort gespeichert.")
IGNORE_TIP = ("Lässt Calibre-Buch und tolino-Kopie unverändert. Der Unterschied "
              "wird nicht erneut gemeldet und nichts übertragen.")
DOWNLOAD_TIP = "Speichert diese tolino-Kopie sofort als Datei. Der Speicherort wird abgefragt."
REPLACE_LEAD = "Hochladen ersetzt die tolino-Kopie:"
LOSS_LEAD = "Ersetzt die tolino-Kopie:"
LOSS_BODY = "Lesestatus, Lesefortschritt und Sammlungen gehen verloren."
METADATA_REASON = "Die Angaben unterscheiden sich zwischen Calibre und tolino."
NO_COPY_REASON = "Keine passende tolino-Kopie gefunden."
NO_TOLINO_REASON = "Noch nicht in tolino."
FILE_CHANGED_REASON = "Die Buchdatei unterscheidet sich."
UPLOAD_CHOSEN_REASON = "Hochladen wurde für dieses Buch gewählt."
ACTION_HINT = ("«Vorschläge neu anwenden» ersetzt eigene Auswahlen. "
               "«Alle Aktionen zurücksetzen» lässt gespeicherte "
               "Buchzuordnungen bestehen.")
DISABLED_TIPS = {
    "upload_no_book": "Nur in tolino – es gibt keine Calibre-Datei zum Hochladen.",
    "metadata_no_cloud": "Nur in Calibre – es gibt in tolino nichts zu aktualisieren.",
    "metadata_no_book": "Kein Calibre-Buch – nichts zu aktualisieren.",
    "read_unknown": "Lesestatus unbekannt – nicht geladen.",
    "read_no_cloud": "Geht erst, wenn das Buch in tolino liegt.",
    "upload_duplicate": "Kann ein Duplikat erzeugen.",
}
_ACTION_BY_KEY = {spec.key: spec for spec in _ACTION_SPECS}


def action_label(key, selected=False):
    """Beschriftung für die Aktion, die den aktuellen Auswahlzustand umschaltet."""
    return _ACTION_BY_KEY[key].menu_labels[1 if selected else 0]


def action_tip(key, state="select"):
    """Tooltip einer Aktion aus ihrem Deskriptor."""
    return _ACTION_BY_KEY[key].tips[state]


def delete_label(marked):
    """Beschriftung der Löschvormerkung passend zum aktuellen Zustand."""
    spec = _CLOUD_DELETE_SPECS[_CLEAR_CLOUD if marked else _DELETE_CLOUD]
    return spec.label


def delete_tip(marked):
    """Tooltip der Löschvormerkung passend zum aktuellen Zustand."""
    return _CLOUD_DELETE_SPECS[_CLEAR_CLOUD if marked else _DELETE_CLOUD].tip


def _row_title(row):
    return row.get("title") or "Ohne Titel"


def _stage_choice(row, upload=None, metadata=None, explanation=None):
    """Auswahl und Erklärung einer Zeile setzen, ohne die Ansicht anzufassen."""
    if upload is not None:
        row["upload"] = bool(upload)
    if metadata is not None:
        row["metadata"] = bool(metadata)
    if explanation is not None:
        row["explanation"] = explanation


def _mark_action(row, kind, status="changed"):
    row.update(status=status, group="action", match_reason="manual",
               manual_action=kind)


def apply_metadata_row(row):
    _mark_action(row, "metadata")
    _stage_choice(row, False, True,
        "Titel, Autor und ISBN werden beim Synchronisieren aus Calibre in tolino aktualisiert.")
    return "Buchangaben für «%s» ausgewählt." % _row_title(row)


def apply_upload_row(row):
    _mark_action(row, "upload")
    _stage_choice(row, True, False,
        "Die Calibre-Datei wird hochgeladen und ersetzt die tolino-Kopie.")
    return "Hochladen für «%s» ausgewählt." % _row_title(row)


def set_upload_row(row, enabled):
    if _IS_DELETED(row) or (enabled and not row_capabilities(row)["upload"]):
        return None
    _stage_choice(row, True if enabled else False,
                  False if enabled else None)
    return "Hochladen für «%s» %s." % (
        _row_title(row), "ausgewählt" if enabled else "abgewählt")


def set_metadata_row(row, enabled):
    if _IS_DELETED(row) or (enabled and not row_capabilities(row)["metadata"]):
        return None
    _stage_choice(row, False if enabled else None,
                  True if enabled else False)
    return "Buchangaben für «%s» %s." % (
        _row_title(row), "ausgewählt" if enabled else "nicht ausgewählt")


def fallback_upload_row(row):
    row["candidate_ids"] = []
    _mark_action(row, "upload", status="new_in_calibre")
    _stage_choice(row, True, False,
        "Keine passende tolino-Kopie gefunden – wird als neue Kopie hochgeladen.")
    return "Hochladen für «%s» ausgewählt." % _row_title(row)


def ignore_row(row):
    if row.get("file_changed"):
        row["status"], row["group"], row["match_reason"] = "changed", "action", ""
        row["explanation"] = "Unterschied ignoriert – die Buchdatei unterscheidet sich."
    else:
        row["status"], row["group"], row["match_reason"] = "identical", "unchanged", "conflict_ignored"
        row["explanation"] = "Unterschied ignoriert – die tolino-Kopie bleibt unverändert."
    row["upload"] = row["metadata"] = False
    row["manual_action"] = ""
    return ("Unterschied für «%s» ignoriert. Die tolino-Kopie bleibt unverändert."
            % _row_title(row))


def pair_row(row, candidate, tolino_id):
    candidate_ids = [str(item) for item in (row.get("candidate_ids") or ())]
    row.update(
        tolino_id=tolino_id, remote_title=candidate.get("title"),
        remote_authors=candidate.get("authors"), remote_isbn=candidate.get("isbn"),
        progress=candidate.get("progress"), file_changed=False,
        match_reason="manual", candidate_ids=[], stale_cloud_id="")
    row["read"].known = candidate["read"].known
    row["read"].cloud = candidate["read"].cloud
    row["read"].chosen = candidate["read"].cloud
    if _metadata_differs(row, candidate):
        _mark_action(row, "metadata")
        row["explanation"] = ("Manuell zugeordnet. Titel, Autor oder ISBN weichen ab – "
                              "Buchangaben werden aus Calibre übernommen.")
        row["metadata"] = bool(row_capabilities(row)["metadata"])
    else:
        row["status"] = "identical"
        row["group"] = "unchanged"
        row["explanation"] = "Manuell zugeordnet – keine Unterschiede in den geprüften Angaben."
        row["metadata"] = False
        row["manual_action"] = ""
    row["upload"] = False
    return candidate_ids


def release_candidates(remote_by_id, candidate_owners, candidate_ids,
                       picked_id, paired_row):
    for candidate_id in candidate_ids:
        if candidate_id == picked_id: continue
        if any(other is not paired_row and not _IS_DELETED(other)
               for other in candidate_owners.get(candidate_id, ())):
            continue
        row = remote_by_id.get(candidate_id)
        if row is not None and row.get("status") == "review":
            row["status"] = "only_tolino"
            row["group"] = "tolino_only"
            row["explanation"] = (
                "Nur in tolino – kann heruntergeladen oder gelöscht werden.")


def toggle_delete_row(row, label):
    if _IS_DELETED(row):
        _CLOUD_DELETE_SPECS[_CLEAR_CLOUD].action(row)
        return "Löschung für «%s» aufgehoben." % label
    if not _CAN_DELETE(row):
        return None
    _CLOUD_DELETE_SPECS[_DELETE_CLOUD].action(row)
    return "Löschung für «%s» vorgemerkt." % label


def _choice_predicate(key, enabled):
    return lambda row: (bool(row_capabilities(row).get(key))
                        and row_choice(row, key) != enabled)


# EINE Tabelle für Zeilenmenü, Sichtbarkeit und Ausführung. Die Auswahl-
# einträge entstehen aus denselben Deskriptoren wie Spalten und Texte;
# Herunterladen und Löschvormerkung ergänzen nur ihre eigenen Aktionen.
ROW_ACTIONS = tuple(
    (spec.menu_labels[0 if enabled else 1], "set_column_for_marked_rows",
     (spec.key, enabled), _choice_predicate(spec.key, enabled))
    for spec in _ACTION_SPECS for enabled in (True, False)
) + (
    (DOWNLOAD_LABEL, "download_selected", (),
     lambda row: row_capabilities(row)["download"]),
) + tuple((spec.label, method, (), spec.predicate)
          for method, spec in _CLOUD_DELETE_SPECS.items())

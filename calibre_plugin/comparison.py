"""Conservative Calibre-to-tolino inventory comparison and sync signatures."""
import hashlib

from .identifiers import state_entry, valid_book_uuid
from .library import normalize_formats, preferred_format
from .matching import author_tokens, authors_match, canonical_isbn, is_valid_isbn, normalize_match_text, normalize_title

# Felder, die zu genau EINER Cloud-Kopie gehoeren: nach einem Kopiewechsel
# wertlos. Dieselbe Liste nutzen Zuruecksetzen und Drei-Wege-Merge.
COPY_BOUND_FIELDS = ("reading", "collections", "meta_verified_fp", "manual_pair",
                     "conflict_ignored")


def _file_changed(metadata, previous_entry, format_name):
    if not format_name: return False
    current = content_fingerprint(metadata, format_name)
    previous = str(previous_entry.get("content_fp") or "")
    return bool(current and previous and current != previous)


def comparison_group(status):
    """UI-Gruppe einer Vergleichszeile (stabil und ohne Qt)."""
    if status in ("new_in_calibre", "changed"): return "action"
    if status in ("review", "duplicate_tolino", "not_matchable"): return "review"
    if status == "identical": return "unchanged"
    return "tolino_only"


_REASON_EXPLANATIONS = {
    "title_only": ("Nur der Titel stimmt überein. Mit «Offene Punkte klären» "
                   "die richtige tolino-Kopie zuordnen – ein Upload würde "
                   "sonst ein Duplikat erzeugen."),
    "ambiguous": ("Mehrere tolino-Kopien passen. Mit «Offene Punkte klären» "
                  "die richtige Kopie zuordnen."),
    "conflict": ("Autor oder ISBN weichen ab. Mit «Offene Punkte klären» "
                 "Buchangaben abgleichen oder neu hochladen."),
    "conflict_ignored": "Konflikt ignoriert – die tolino-Kopie bleibt unverändert.",
}


def _row_explanation(status, match_reason, file_changed):
    reason = _REASON_EXPLANATIONS.get(match_reason)
    if reason: return reason
    if file_changed: return "Buchdatei unterscheidet sich – Hochladen lädt die neue Datei."
    if status == "identical":
        if match_reason == "title_author": return "Titel und Autor stimmen mit tolino überein."
        return 'In beiden vorhanden, keine Unterschiede in den geprüften Angaben gefunden.'
    if status == "new_in_calibre": return "Noch nicht in tolino – kann hochgeladen werden."
    return "Nur die Buchangaben unterscheiden sich – ein erneuter Upload ist nicht nötig."


def _same_comparison_fields(metadata, remote):
    values = {
        "title": str(metadata.get("title") or ""),
        "authors": str(metadata.get("authors") or ""),
        "isbn": str(metadata.get("isbn") or ""),
    }
    for field, local in values.items():
        remote_value = remote.get(field)
        if not str(local or "").strip() or not str(remote_value or "").strip(): continue
        if field == "isbn":
            if canonical_isbn(local) != canonical_isbn(remote_value): return False
        elif normalize_match_text(local) != normalize_match_text(remote_value): return False
    return True


class ReadState:
    """Lesestatus einer Vergleichszeile.

    Vier Fakten an einem Ort: ``known`` (Cloud-Antwort lesbar?), ``cloud``
    (Stand in tolino), ``chosen`` (Auswahl im Fenster) und ``local``
    (Calibre-Spalte, reine Anzeige). ``changed`` ist die einzige Regel,
    nach der übertragen wird.
    """

    __slots__ = ("known", "cloud", "chosen", "local")

    def __init__(self, known=True, cloud=False, chosen=None, local=None):
        self.known, self.cloud = bool(known), bool(cloud)
        self.chosen = self.cloud if chosen is None else bool(chosen)
        self.local = local

    @property
    def changed(self):
        """Übertragen wird nur eine Änderung -- und nur bei bekanntem Stand."""
        return self.known and self.chosen != self.cloud


def _read_flags(tolino_id, read_known, read_ids):
    is_read = read_known and bool(tolino_id) and str(tolino_id) in read_ids
    return ReadState(known=read_known, cloud=is_read)


class ProgressState:
    """Lesefortschritt einer Vergleichszeile – nur Anzeige, nie Auswahl.

    ``known=False`` bedeutet, dass sync-data nicht gelesen werden konnte.
    Ein bekannter Stand ohne Bookmark hat ``percent=None`` und bleibt leer;
    das ist nicht dasselbe wie 0 Prozent.
    """

    __slots__ = ("known", "percent", "current", "last")

    def __init__(self, known=True, percent=None, current="", last=""):
        self.known = bool(known)
        self.current, self.last = (str(current or '').strip(), str(last or '').strip())
        try:
            value = round(float(percent))
        except (TypeError, ValueError, OverflowError):
            value = None
        self.percent = value if value is not None and 0 <= value <= 100 else None

    @property
    def text(self):
        if not self.known: return "unbekannt"
        if self.percent is None: return ""
        text = "%d %%" % self.percent
        if self.current and self.last:
            text += " · %s/%s" % (self.current, self.last)
        return text


def _progress_state(tolino_id, progress_known, progress_by_id):
    if not progress_known: return ProgressState(known=False)
    item = progress_by_id.get(str(tolino_id)) if tolino_id and isinstance(progress_by_id, dict) else None
    if not isinstance(item, dict): return ProgressState()
    return ProgressState(percent=item.get('percent'), current=item.get('current', ''), last=item.get('last', ''))


_READING_STATUSES = frozenset(("identical", "changed"))


def reading_state(entry):
    """Den veränderbaren Lesebereich eines State-Eintrags sicher anlegen."""
    reading = entry.get("reading")
    if not isinstance(reading, dict):
        reading = {}
        entry["reading"] = reading
    return reading


def _matched_reading_rows(comparison):
    for row in comparison or ():
        if (not isinstance(row, dict)
                or row.get("status") not in _READING_STATUSES):
            continue
        book_id = row.get("book_id")
        tolino_id = str(row.get("tolino_id") or "").strip()
        if book_id is None or not tolino_id: continue
        yield row, book_id, tolino_id


def _known_reading_values(comparison, key):
    for row, book_id, _tolino_id in _matched_reading_rows(comparison):
        value = row.get(key)
        if value is None or not getattr(value, "known", False): continue
        yield book_id, value


def comparison_read_updates(comparison):
    """Return confirmed (Calibre id, read?) updates for mapped rows."""
    return [(book_id, bool(read.cloud)) for book_id, read in _known_reading_values(comparison, 'read')]


def comparison_progress_updates(comparison):
    """Return confirmed (Calibre id, percent) updates for mapped rows."""
    return [(book_id, progress.percent) for book_id, progress in _known_reading_values(comparison, 'progress')]


def store_reading_state(state, comparison):
    """Store confirmed cloud reading values in the queried account state."""
    if not isinstance(state, dict): return
    for row, book_id, tolino_id in _matched_reading_rows(comparison):
        key = valid_book_uuid(row.get("uuid"))
        if not key: continue
        read = row.get("read")
        progress = row.get("progress")
        read_known = bool(read is not None and getattr(read, "known", False))
        progress_known = bool(progress is not None and getattr(progress, 'known', False))
        if not (read_known or progress_known): continue
        entry = state_entry(state, key, create=True)
        recorded = str(entry.get("tolino_id") or "").strip()
        if recorded and recorded != tolino_id: continue
        entry["tolino_id"] = tolino_id
        entry["calibre_id"] = book_id
        reading = reading_state(entry)
        if read_known:
            reading["read"] = bool(read.cloud)
        if progress_known:
            # Beim Kontowechsel wird nur der Prozentwert gebraucht;
            # Position und current/last liefert der frische Cloud-Stand.
            reading["progress"] = {"percent": progress.percent}


class _RemoteIndex:
    """Cloud-Zeilen plus Lookup-Indizes -- in derselben Reihenfolge.

    Die Indizes ersetzen die frueher quadratische Suche je Buch; `matched`
    entscheidet weiterhin, ob eine Zeile noch frei ist.
    """

    __slots__ = ("rows", "by_tolino_id", "by_isbn", "by_title", "title_counts")

    def __init__(self, rows):
        self.rows = rows
        self.by_tolino_id, self.by_isbn = {}, {}
        self.by_title, self.title_counts = {}, {}
        for index, row in enumerate(rows):
            self.by_tolino_id.setdefault(row["tolino_id"], []).append(index)
            row_isbn = canonical_isbn(row["isbn"])
            if row_isbn and is_valid_isbn(row_isbn):
                self.by_isbn.setdefault(row_isbn, []).append(index)
            if not row["normalized_title"]: continue
            title = row["normalized_title"]
            self.title_counts[title] = self.title_counts.get(title, 0) + 1
            self.by_title.setdefault(title, []).append(index)


def _comparison_row(book_id, title, authors, isbn, tolino_id, status, read,
                    progress, explanation, group=None, **extra):
    row = {
        "book_id": book_id,
        "title": title,
        "authors": authors,
        "isbn": isbn,
        "tolino_id": tolino_id,
        "status": status,
        "group": comparison_group(status) if group is None else group,
        "read": read,
        "progress": progress,
        "explanation": explanation,
    }
    row.update(extra)
    return row


def _remote_rows(inventory, read_known, read_ids, progress_known,
                 progress_by_id):
    rows = []
    seen = set()
    for record in inventory:
        tolino_id = record["tolino_id"]
        # Derselbe Cloud-Datensatz zweimal geliefert: einmal anzeigen.
        if tolino_id in seen: continue
        seen.add(tolino_id)
        rows.append(_comparison_row(
            None, record["title"], record["authors"], record["isbn"],
            tolino_id, "only_tolino",
            _read_flags(tolino_id, read_known, read_ids),
            _progress_state(tolino_id, progress_known, progress_by_id),
            "Nur in tolino – kann heruntergeladen oder gelöscht werden.",
            file_changed=False,
            normalized_title=normalize_title(record["title"])))
    return rows


def _reserved_rows(state, remote):
    reserved = {}
    if not isinstance(state, dict): return reserved
    for key, entry in state.items():
        stored = str(entry.get('tolino_id') or '').strip() if isinstance(entry, dict) else ''
        for index in remote.by_tolino_id.get(stored, ()) if stored else ():
            reserved.setdefault(index, str(key))
    return reserved


def _find_remote_match(index, stored_id, local_isbn, title_key,
                       authors, matched, reserved, book_uuid):
    local_isbn = canonical_isbn(local_isbn)

    def free(items):
        """Freie Kandidaten; fremde gespeicherte Zuordnungen bleiben tabu."""
        return [item for item in items if item not in matched and reserved.get(item) in (None, book_uuid)]

    attempts = []
    if stored_id:
        attempts.append((index.by_tolino_id.get(stored_id, ()), "stored_id"))
    if is_valid_isbn(local_isbn):
        attempts.append((index.by_isbn.get(local_isbn, ()), "isbn"))
    if title_key:
        attempts.append(([
            item for item in index.by_title.get(title_key, ())
            if authors_match(authors, index.rows[item]["authors"])],
            "title_author"))
    for indexes, reason in attempts:
        candidates = free(indexes)
        if len(candidates) == 1: return candidates[0], reason, False, []
        if len(candidates) > 1: return None, "ambiguous", True, candidates
    return None, "", False, []


def _metadata_conflict(remote, authors, local_isbn):
    remote_authors = remote["authors"]
    if (author_tokens(authors) and author_tokens(remote_authors)
            and not authors_match(authors, remote_authors)):
        return True
    local_isbn = canonical_isbn(local_isbn)
    remote_isbn = canonical_isbn(remote["isbn"])
    return is_valid_isbn(local_isbn) and is_valid_isbn(remote_isbn) and (local_isbn != remote_isbn)


def _matched_status(metadata, remote, old, selected_format, authors,
                    local_isbn):
    # Gleiche Metadaten dürfen eine geänderte Datei nicht verdecken.
    file_changed = _file_changed(metadata, old, selected_format)
    # Eine vom Nutzer verbundene Kopie bleibt zugeordnet; abweichende
    # Angaben sind dann eine Metadaten-Änderung, kein neuer Prüffall.
    manual_pair = (bool(old.get("manual_pair"))
                   and str(old.get("tolino_id") or "").strip() == remote["tolino_id"])
    ignored_conflict = (bool(old.get("conflict_ignored"))
                        and str(old.get("tolino_id") or "").strip() == remote["tolino_id"])
    conflict = _metadata_conflict(remote, authors, local_isbn)
    if conflict and ignored_conflict:
        # Vom Nutzer ausgenommener Metadaten-Konflikt (z. B. gekauftes
        # Cloud-Buch): keine Buchangaben-Änderung, keine erneute Meldung.
        return (("changed" if file_changed else "identical"),
                "" if file_changed else "conflict_ignored", file_changed)
    if conflict and not manual_pair:
        return "review", "conflict", file_changed
    same_fields = _same_comparison_fields(metadata, remote)
    current_meta_fp = metadata_fingerprint(metadata)
    # Nur ein nach PUT per GET bestaetigter Patch ueberstimmt Inventarwerte.
    # Bewusster Kompromiss: aendert die Cloud den Titel spaeter, gilt die
    # Zeile weiter als gleich -- sonst wuerde jede externe Aenderung sofort
    # wieder ueberschrieben. Die Bestaetigung gilt nur fuer ihre Cloud-Kopie.
    verified_metadata_matches = (
        bool(old.get("meta_verified_fp"))
        and old.get("meta_verified_fp") == current_meta_fp
        and str(old.get("tolino_id") or "").strip() == remote["tolino_id"])
    unchanged = (verified_metadata_matches or same_fields) and not file_changed
    return ("identical" if unchanged else "changed"), "", file_changed


def _title_only_match(remote, title_key, matched, disputed):
    title_candidates = remote.by_title.get(title_key, ()) if title_key else ()
    free_titles = [item for item in title_candidates if item not in matched]
    if not free_titles: return "new_in_calibre", "", []
    disputed.update(free_titles)
    return ("review", "ambiguous" if len(free_titles) > 1 else "title_only",
            free_titles)


def reset_copy_state(entry):
    """Kopiegebundene Werte eines Zustandseintrags entfernen (in place).

    Lesestand, Sammlungen und Metadaten-Bestaetigung gehoeren zu EINER
    Cloud-Kopie und sind nach einem Kopiewechsel wertlos. `content_fp`
    bleibt: er beschreibt die zuletzt hochgeladene lokale Datei und
    beantwortet nur «hat sich meine Datei geaendert?».
    """
    if isinstance(entry, dict):
        for field in COPY_BOUND_FIELDS:
            entry.pop(field, None)
    return entry


def _remember_tolino_match(state, book_uuid, book_id, tolino_id):
    entry = state_entry(state, book_uuid, create=True)
    previous = str(entry.get("tolino_id") or "").strip()
    if previous and previous != str(tolino_id):
        reset_copy_state(entry)
    entry["tolino_id"] = tolino_id
    # Die Calibre-Nummer darf sich aendern (Bibliothek neu aufgebaut);
    # ein setdefault liesse die alte stehen und das Loeschen leerte ein
    # fremdes Buch.
    entry["calibre_id"] = book_id


def _bind_tolino_copy(state, key, book_id, tolino_id):
    entry = state_entry(state, key, create=True)
    previous = str(entry.get("tolino_id") or "").strip()
    if previous != tolino_id:
        reset_copy_state(entry)
    entry["tolino_id"] = tolino_id
    entry["calibre_id"] = book_id
    return entry


def remember_manual_pair(state, book_uuid, book_id, tolino_id):
    """Eine vom Nutzer gewählte Zuordnung dauerhaft merken.

    `manual_pair` hält fest, dass die Zuordnung bewusst gewählt wurde:
    abweichende Angaben gelten danach als zu aktualisierende Metadaten,
    nicht als neuer Konflikt. Bei einem Kopiewechsel fällt das Merkmal
    wie alle kopiegebundenen Werte weg.
    """
    key = valid_book_uuid(book_uuid)
    tolino_id = str(tolino_id or "").strip()
    if not isinstance(state, dict) or not key or not tolino_id:
        return False
    entry = _bind_tolino_copy(state, key, book_id, tolino_id)
    entry["manual_pair"] = True
    entry.pop("conflict_ignored", None)
    return True


def remember_ignored_conflict(state, book_uuid, book_id, tolino_id):
    """Metadaten-Konflikt für genau diese tolino-Kopie dauerhaft ignorieren.

    Die Zuordnung bleibt erhalten; es werden weder Buchangaben noch Dateien
    übertragen und der Konflikt erscheint nicht erneut. Bei einem Kopiewechsel
    fällt die Entscheidung wie alle kopiegebundenen Werte weg.
    """
    key = valid_book_uuid(book_uuid)
    tolino_id = str(tolino_id or "").strip()
    if not isinstance(state, dict) or not key or not tolino_id:
        return False
    entry = _bind_tolino_copy(state, key, book_id, tolino_id)
    entry["conflict_ignored"] = True
    return True


def _local_comparison_row(book_id, metadata, remote, state, reserved,
                          preferred_formats, matched, disputed, read_known,
                          read_ids, progress_known, progress_by_id,
                          read_column=False):
    # Ignorierte Bücher bleiben zugeordnet, erhalten aber keine Aktion.
    ignored = bool(metadata.get("ignored"))
    book_uuid = valid_book_uuid(metadata.get("uuid"))
    title = str(metadata.get("title") or "")
    authors = str(metadata.get("authors") or "")
    isbn = str(metadata.get("isbn") or "")
    old = state_entry(state, book_uuid)
    stored_id = str(old.get("tolino_id") or "").strip()
    title_key = normalize_title(title)
    selected_format = preferred_format(metadata.get("formats"), preferred_formats)
    local_isbn = canonical_isbn(isbn)
    remote_index, match_reason, ambiguous, candidates = _find_remote_match(
        remote, stored_id, local_isbn, title_key, authors, matched,
        reserved, book_uuid)
    if remote_index is None and not ambiguous and ignored and title_key:
        # «Nicht synchronisieren» darf eine vorhandene tolino-Kopie nicht als
        # unzugeordnet zurücklassen. Reicht der eindeutige Titel, gilt die
        # Kopie als zugeordnet und bleibt ohne Aktion.
        free_titles = [
            index for index in remote.by_title.get(title_key, ())
            if index not in matched
            and reserved.get(index) in (None, book_uuid)]
        if len(free_titles) == 1:
            remote_index, match_reason = free_titles[0], "title"
    file_changed = False
    tolino_id = ""
    status = "new_in_calibre"
    candidate_indexes, remote_fields = [], {}
    if remote_index is not None:
        matched.add(remote_index)
        remote_row = remote.rows[remote_index]
        tolino_id = remote_row["tolino_id"]
        status, override, file_changed = _matched_status(metadata, remote_row, old, selected_format, authors, local_isbn)
        if override:
            match_reason = override
        if ((status == "review" and match_reason == "conflict")
                or status == "changed"):
            # Für «Offene Punkte klären»: beide Fassungen nebeneinander zeigen.
            remote_fields = {"remote_title": remote_row["title"],
                             "remote_authors": remote_row["authors"],
                             "remote_isbn": remote_row["isbn"]}
        if book_uuid and tolino_id and (status != "review" or ignored):
            _remember_tolino_match(state, book_uuid, book_id, tolino_id)
    elif ambiguous:
        status = "review"
        disputed.update(candidates)
        candidate_indexes = list(candidates)
    else:
        status, match_reason, candidate_indexes = _title_only_match(remote, title_key, matched, disputed)

    row = _comparison_row(
        book_id, title, authors, isbn, tolino_id, status,
        _read_flags(tolino_id, read_known, read_ids),
        _progress_state(tolino_id, progress_known, progress_by_id),
        (("In Calibre als «ignoriert» markiert (#tolino_ignore) – wird "
          "weder hochgeladen noch abgeglichen.") if ignored
         else _row_explanation(status, match_reason, file_changed)),
        group="ignored" if ignored else comparison_group(status),
        uuid=book_uuid or str(metadata.get("uuid") or ""),
        stale_cloud_id=(stored_id if status == "new_in_calibre"
                        and not tolino_id and stored_id else ""),
        ignored=ignored, match_reason=match_reason,
        candidate_ids=[remote.rows[index]["tolino_id"]
                       for index in candidate_indexes],
        file_changed=file_changed,
        has_preferred_format=bool(selected_format),
        **remote_fields)
    if read_column:
        row["read_column"] = True
        local = metadata.get("calibre_read")
        row["read"].local = None if local is None else bool(local)
    return row


def _review_row(row, status, explanation):
    return dict(row, status=status, group="review", explanation=explanation)


def _leftover_remote_row(row, disputed, title_counts, row_index):
    if row_index in disputed:
        return _review_row(row, 'review',
            'Möglicher Treffer, nicht eindeutig – mit «Offene Punkte klären» zuordnen.')
    if not row["title"]:
        return _review_row(row, 'not_matchable',
            'tolino-Datensatz ohne Titel – nicht zuordenbar. Mit «Offene Punkte klären» prüfen und bei Bedarf löschen.')
    if title_counts.get(row["normalized_title"], 0) > 1:
        return _review_row(row, 'duplicate_tolino',
            'Titel mehrfach in tolino – mit «Offene Punkte klären» überzählige Kopien zum Löschen vormerken.')
    return row


def compare_inventory(metadata_by_id, state, inventory, preferred_formats=(),
                      read_ids=None, read_column=False, progress_by_id=None):
    """Return deterministic local/remote rows for the pre-sync confirmation view.

    Matching is deliberately conservative and ordered:

    1. the stored tolino ID (sync state or account-specific ``#tolino_id``),
    2. one unique *valid* ISBN,
    3. one unique normalized title+author pair.

    A title alone, multiple hits on one key and conflicting authors or ISBNs
    all yield ``review`` rows; no hit is picked by list position, so neither
    an automatic upload nor ``identical`` follows from them.

    ``read_ids`` are tolino IDs already read in the selected account; they
    prefill the cloud selection, while ``None`` means «status unknown» and is
    carried as ``read_known=False``. ``read_column`` only attaches Calibre's
    ``#tolino_read`` for display. ``progress_by_id=None`` means «not loaded»,
    an empty mapping «no bookmarks»; progress is never written back.
    """
    preferred_formats = normalize_formats(preferred_formats)
    read_known = read_ids is not None
    read_ids = {str(item) for item in read_ids if str(item or '').strip()} if read_known else set()
    progress_known = progress_by_id is not None
    progress_by_id = ({str(key): value for key, value in progress_by_id.items()}
                      if progress_known and isinstance(progress_by_id, dict)
                      else {})
    rows = _remote_rows(inventory, read_known, read_ids, progress_known, progress_by_id)
    remote = _RemoteIndex(rows)
    reserved = _reserved_rows(state, remote)
    matched = set()
    disputed = set()
    local_rows = []
    for book_id, metadata in metadata_by_id.items():
        local_rows.append(_local_comparison_row(
            book_id, metadata, remote, state, reserved, preferred_formats,
            matched, disputed, read_known, read_ids,
            progress_known, progress_by_id, read_column))
    for index, row in enumerate(remote.rows):
        if index not in matched:
            local_rows.append(_leftover_remote_row(row, disputed, remote.title_counts, index))
    return local_rows


def comparison_sort_key(row):
    """Sortierschlüssel des Bestandsvergleichs: Aktionen zuerst, dann Titel."""
    return (
        0 if row.get("upload") else 1,
        0 if row.get("metadata") else 1,
        str(row.get("title") or "").casefold(),
        str(row.get("authors") or "").casefold(),
        str(row.get("isbn") or ""),
    )


def metadata_fingerprint(metadata):
    """Hash of the fields pushed in place to tolino instead of uploaded."""
    value = "%s|%s|%s|%s" % (
        metadata.get("title", ""),
        metadata.get("authors", ""),
        metadata.get("isbn", ""),
        metadata.get("series", ""),
    )
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def content_fingerprint(metadata, format_name):
    """Hash uuid, format and size/mtime; return '' if no signature was read.

    This is not a content hash: equal size and mtime can hide file changes.
    """
    signatures = metadata.get("format_signatures")
    signature = str(signatures.get(format_name) or '') if isinstance(signatures, dict) else ''
    if not signature: return ""
    value = "%s|%s|%s" % (metadata.get("uuid", ""), format_name, signature)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()

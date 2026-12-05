"""Persistent settings and account state for tolino Cloud Sync."""
import contextlib
import copy
import errno
import json
import os
import threading
import time

from calibre.utils.config import JSONConfig

from .comparison import COPY_BOUND_FIELDS
from .jwt import issued_at as _issued_at, lifetime_seconds as _lifetime

# Der alte Name bleibt: eine Umbenennung ohne Migration verliert Konten.
PREFERENCE_NAMESPACE = "plugins/Tolino Cloud Sync Lite"
PREFERENCES = JSONConfig(PREFERENCE_NAMESPACE)
DEFAULT_ACCOUNT_NAME = "default"
PREFERRED_FORMATS = "preferred_formats"
DEFAULT_ACCOUNT = {
    "name": DEFAULT_ACCOUNT_NAME,
    "partner_id": 1,
    "hardware_id": "",
    "refresh_token": "",
    "refresh_rotated_at": 0,
    "access_token": "",
    "access_expires_at": 0,
    "state": {},
}
# Eine Quelle fuer Schluessel und Reihenfolge: kein zweiter Driftpunkt.
ACCOUNT_KEYS = tuple(key for key in DEFAULT_ACCOUNT if key != "name")
_SETTINGS_LOCK = threading.RLock()
# Nur die Oberflaeche wartet nicht auf eine laufende Token-Rotation; ohne
# Budget gilt das Warten, damit ein Sync nicht mitten im Lauf abbricht.
LOCK_BUDGET = 5.0
_BUSY_ERRNOS = (errno.EACCES, errno.EAGAIN, errno.EINTR)
_LOCK_BUDGET = threading.local()
_UNSET = object()
# Signatur des zuletzt gelesenen Stands:
# (Pfad, mtime_ns, Groesse, Inode, ctime_ns).
_RELOAD_SIGNATURE = None
# `_SETTINGS_LOCK` gilt nur in diesem Prozess; eine zweite Calibre-Instanz
# kann dieselbe Datei schreiben. Wo verfuegbar, schuetzt eine Dateisperre.
_LOCK_STATE = threading.local()


def _restrict_permissions(path):
    """Die Einstellungsdatei gehoert nur dem Eigentuemer (best effort).

    Sie enthaelt den einzigen gespeicherten Refresh-Token; Calibre legt sie
    mit der Standard-umask an. Windows kennt keine POSIX-Rechte -- dort
    bleibt der Schutz beim Benutzerprofil.
    """
    if not path or os.name == "nt":
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


@contextlib.contextmanager
def settings_write_budget(seconds=None):
    """Dateisperre in diesem Thread hoechstens ``seconds`` warten lassen.

    Nur die Oberflaeche setzt das Budget: sie darf beim Schliessen und beim
    Kontowechsel nicht auf eine laufende Token-Rotation warten. Ein
    Hintergrund-Lauf wartet weiter, statt mitten im Sync abzubrechen.
    """
    previous = getattr(_LOCK_BUDGET, "seconds", None)
    _LOCK_BUDGET.seconds = LOCK_BUDGET if seconds is None else seconds
    try:
        yield
    finally:
        _LOCK_BUDGET.seconds = previous


def _lock_handle(handle):
    """Sperrt die Settings-Datei; mit Budget nach Ablauf mit TimeoutError.

    Sperrfehler werden weitergegeben: ungesperrt zu schreiben koennte fremde
    Token ueberschreiben. Fehlt der Sperrmechanismus ganz, bleibt es beim
    Prozess-Lock.
    """
    seconds = getattr(_LOCK_BUDGET, "seconds", None)
    deadline = None if seconds is None else time.monotonic() + seconds
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        lock = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        busy = lambda exc: (getattr(exc, "winerror", None) == 33
                            or exc.errno in _BUSY_ERRNOS
                            or exc.errno == errno.EDEADLK)
    else:
        import fcntl
        lock = lambda: fcntl.flock(
            handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        busy = lambda exc: exc.errno in _BUSY_ERRNOS
    while True:
        try:
            lock()
            return
        except OSError as exc:
            if not busy(exc):
                raise
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(
                    "Die Einstellungsdatei ist gesperrt.") from exc
            time.sleep(0.05)


@contextlib.contextmanager
def _settings_file_lock():
    """Sperrdatei neben dem Speicher; im selben Thread wiederverwendbar.

    Ohne Sperrdatei bleibt nur `_SETTINGS_LOCK` (best effort). Scheitert das
    Sperren selbst, bricht der Schreibvorgang ab -- ungesperrt zu schreiben
    ersetzte sonst einen fremden Stand. Verschachtelte Aufrufe sperren nicht
    erneut.
    """
    depth = getattr(_LOCK_STATE, "depth", 0)
    if depth:
        _LOCK_STATE.depth = depth + 1
        try:
            yield
        finally:
            _LOCK_STATE.depth = depth
        return
    handle, path = None, getattr(PREFERENCES, "file_path", None)
    if path:
        try:
            handle = open(str(path) + ".lock", "a+b")
        except OSError:
            # Keine Sperrdatei (unschreibbares Verzeichnis): best effort.
            handle = None
        if handle is not None:
            _restrict_permissions(str(path) + ".lock")
            try:
                if os.fstat(handle.fileno()).st_size == 0:
                    # msvcrt sperrt ein Byte; eine leere Datei liesse sich
                    # nicht sperren.
                    handle.write(b"\0")
                    handle.flush()
                _lock_handle(handle)
            except ImportError:
                pass
            except OSError:
                # Gesperrt wurde nicht: ungesperrt weiterzuschreiben koennte
                # einen fremden Stand ersetzen. Der Aufrufer bricht ab.
                handle.close()
                raise
    _LOCK_STATE.depth = 1
    try:
        yield
    finally:
        _LOCK_STATE.depth = 0
        if handle is not None:
            handle.close()


@contextlib.contextmanager
def settings_write_lock():
    """Keep cooperating settings writers out until a rotation is saved.

    Reihenfolge: erst Datei-, dann Prozess-Lock. Leser nehmen nur den
    Prozess-Lock und warten deshalb nie auf einen Netzaustausch.
    """
    with _settings_file_lock(), _SETTINGS_LOCK:
        yield


@contextlib.contextmanager
def token_rotation_lock():
    """Dateisperre fuer einen Token-Tausch -- ohne den Prozess-Lock.

    Ein Tausch laeuft im Netz und kann dutzende Sekunden dauern. Der
    Prozess-Lock ueber diese Zeit wuerde jeden Lesezugriff im GUI-Thread
    (Status, Konto-Uebersicht) blockieren. Die Sperrdatei genuegt, um eine
    zweite Calibre-Instanz vom gleichzeitigen Einloesen desselben
    Einmal-Tokens abzuhalten. Schreibvorgaenge nehmen zuerst die Datei-,
    dann die Prozess-Sperre und warten damit, bis der Tausch fertig ist.
    """
    with _settings_file_lock():
        yield


def _reload():
    """Datei nur bei geaenderter Signatur lesen; vollstaendiges JSON zaehlt.

    Andere Prozesse schreiben dieselbe Datei. Die Signatur aus Pfad,
    ``st_mtime_ns``, Groesse, Inode und ``st_ctime_ns`` macht die haeufigen
    Zugriffe (Status, Kontoueversicht) fast kostenlos: bei Gleichstand bleibt
    der Stand im Speicher. Aendert sich die Signatur, wird der Rohinhalt
    gelesen; nur vollstaendiges JSON wird uebernommen -- Calibres `refresh()`
    naehme auch eine halbe Datei samt Konten. Inode und ctime verengen das
    Fenster; auf POSIX deckt ctime auch eine gleich grosse Ersetzung mit
    wiederhergestellter mtime auf. Bleibt die Signatur vollstaendig gleich,
    gilt der Speicherstand -- der bewusste Preis dafuer, die Datei nicht bei
    jedem Zugriff zu lesen.

    ``False`` heisst: vorhanden, aber unbrauchbar (gesperrt, E/A-Fehler,
    halb geschrieben). Lesen bleibt dann beim letzten guten Stand, ein
    Schreibvorgang bricht ab; das ist nicht dasselbe wie «keine Datei».
    """
    global _RELOAD_SIGNATURE
    with _SETTINGS_LOCK:
        path = getattr(PREFERENCES, "file_path", None)
        if not path:
            return True
        path = str(path)
        try:
            stat = os.stat(path)
        except FileNotFoundError:
            # Keine Datei: der Cache ist der Stand (frische Installation oder
            # gerade geloescht). Ein spaeter angelegter Stand wird erkannt.
            return True
        except OSError:
            # Datei existiert, ist aber nicht pruefbar: Cache behalten und
            # Schreibvorgaenge abbrechen.
            return False
        signature = (path, stat.st_mtime_ns, stat.st_size,
                     stat.st_ino, stat.st_ctime_ns)
        if signature == _RELOAD_SIGNATURE:
            return True
        try:
            with open(path, "rb") as handle:
                raw = handle.read()
        except FileNotFoundError:
            # Zwischen `stat` und `open` entfernt: der Cache ist der Stand.
            return True
        except OSError:
            # Datei existiert, ist aber nicht lesbar: Cache behalten und
            # Schreibvorgaenge abbrechen, statt den alten Stand ueber einen
            # fremden oder neueren zu schreiben.
            return False
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            data = None
        if not isinstance(data, dict):
            # Halb geschrieben: nicht uebernehmen und jeden Schreibvorgang
            # abbrechen, statt die halbe Datei zu ersetzen. Die Signatur
            # bleibt alt, damit jeder weitere Zugriff es erneut versucht.
            return False
        # `clear`/`update` umgehen Calibres committendes `__setitem__`:
        # ein Lesevorgang darf die Datei nicht schreiben.
        dict.clear(PREFERENCES)
        dict.update(PREFERENCES, data)
        _RELOAD_SIGNATURE = signature
        return True


def _commit():
    """Schreiben abschliessen; die Datei bleibt Eigentum des Nutzers.

    ``False`` heisst: der Stand liegt nur im Speicher. Unter Windows scheitert
    der atomare Ersatz an einer schreibgeschuetzten oder von aussen gesperrten
    Datei; der Aufrufer meldet «nicht speicherbar» statt eines Tracebacks.
    Nach einem Fehlschlag wird die Lesesignatur verworfen: der Speicher kann
    den nicht geschriebenen Stand tragen, der naechste Zugriff muss die Datei
    wieder als Quelle nehmen.
    """
    global _RELOAD_SIGNATURE
    try:
        PREFERENCES.commit()
    except OSError:
        _RELOAD_SIGNATURE = None
        return False
    _restrict_permissions(getattr(PREFERENCES, "file_path", None))
    return True


def load_state(raw):
    """Load the saved state mapping; malformed or absent values are empty."""
    return raw if isinstance(raw, dict) else {}


# Zustandseinträge müssen tief kopiert werden: sonst teilen Worker und
# Einstellungen dieselben Dicts und Listen.
def _account(value, fallback_name=DEFAULT_ACCOUNT_NAME, copy_state=True):
    """Return one clean account record with an independent state mapping."""
    source = value if isinstance(value, dict) else {}
    result = dict(DEFAULT_ACCOUNT)
    result.update({key: source[key] for key in ACCOUNT_KEYS if key in source})
    result["name"] = str(source.get("name") or fallback_name).strip() or fallback_name
    state = load_state(source.get("state"))
    result["state"] = copy.deepcopy(state) if copy_state else state
    return result


def _named_accounts(raw):
    """Namen und Rohdatensatz je Konto, ohne andere Zustände zu kopieren."""
    if not isinstance(raw, list) or not raw:
        # Auf einer frischen Installation ist das Default-Konto nur virtuell.
        yield DEFAULT_ACCOUNT_NAME, {}
        return
    names = set()
    for index, value in enumerate(raw):
        source = value if isinstance(value, dict) else {}
        fallback = "account-%d" % (index + 1)
        base = str(source.get("name") or fallback).strip() or fallback
        name, number = base, index + 1
        while name in names:
            name, number = "%s-%d" % (base, number), number + 1
        names.add(name)
        yield name, source


def _account_summaries(raw):
    """Kontometadaten für UI und Keep-alive -- ohne die grossen States."""
    return [{"name": name,
             "partner_id": source.get("partner_id", 1),
             "hardware_id": source.get("hardware_id", ""),
             "refresh_token": source.get("refresh_token", "")}
            for name, source in _named_accounts(raw)]


def account_summary(name):
    """Nur Name, Zugang und Geräte-ID eines Kontos (ohne Buchzustand)."""
    with _SETTINGS_LOCK:
        _reload()
        return next((item for item in _account_summaries(
            PREFERENCES.get("accounts", None))
            if item["name"] == name), {})


def _active_name(accounts):
    """Aktives Konto oder das erste vorhandene -- nie ein leerer Name."""
    names = {item["name"] for item in accounts}
    active = str(PREFERENCES.get("active_account", "") or "")
    return active if active in names else accounts[0]["name"]


def settings_writable():
    """True nur, wenn eine Rotation jetzt gespeichert werden koennte.

    Geprueft wird unter dem Schreib-Lock: die Sperrdatei muss erwerbbar sein
    und die Einstellungsdatei lesbar und beschreibbar. So ist die Pruefung
    kein unabhaengiges Versprechen ueber einen spaeteren Zugriff.
    """
    try:
        with settings_write_lock():
            path = getattr(PREFERENCES, "file_path", None)
            if not path or not _reload():
                return False
            try:
                with open(str(path), "r+b"):
                    pass
            except FileNotFoundError:
                # Noch keine Datei: der Commit legt sie an, wenn das
                # Verzeichnis beschreibbar ist.
                return os.access(os.path.dirname(str(path)) or ".", os.W_OK)
            except OSError:
                return False
            return True
    except OSError:
        return False


def settings():
    """Aktuelles Konto und Metadaten -- ohne Buchzustände zu kopieren."""
    with _SETTINGS_LOCK:
        _reload()
        accounts = _account_summaries(PREFERENCES.get("accounts", None))
        active = _active_name(accounts)
        current = next(item for item in accounts if item["name"] == active)
        return {
            PREFERRED_FORMATS: list(PREFERENCES.get(PREFERRED_FORMATS,
                                                    ["EPUB"])),
            "partner_id": current["partner_id"],
            "hardware_id": current["hardware_id"],
            "accounts": accounts,
            "active_account": active,
        }


def _write_account(name, values, *, active=_UNSET, preferred_formats=None,
                   create=True, allow_virtual_default=False, reload=True):
    """Persist one account and optionally the active/format settings.

    ``active`` ist ein Sentinel: übergeben (auch ``None``) bestimmt das aktive
    Konto neu, weggelassen lässt es unberührt. ``reload=False`` nur für
    Aufrufer, die den Stand selbst gelesen und zusammengefuehrt haben.
    Laden und Commit laufen unter beiden Sperren.
    """
    with settings_write_lock():
        name = str(name or "").strip()
        if not name or not isinstance(values, dict):
            return False
        # Eine zweite Instanz oder der Keep-alive kann inzwischen geschrieben
        # haben; `JSONConfig` schreibt beim Commit seinen ganzen Speicherstand
        # zurueck -- ohne Abgleich loescht der gecachte Stand fremde Token.
        if reload and not _reload():
            return False
        raw = PREFERENCES.get("accounts", None)
        records = list(raw) if isinstance(raw, list) else []
        index = next((position for position, (stored, _source) in
                      enumerate(_named_accounts(records))
                      if stored == name), None)
        if not records:
            # Frische Installation: `_named_accounts` liefert dann nur das
            # virtuelle Default-Konto ohne Rohdatensatz. Ob es angelegt
            # wird, entscheiden `create`/`allow_virtual_default` unten.
            index = None
        previous_active = (_active_name(
            [{"name": stored} for stored, _ in _named_accounts(records)])
            if active is not _UNSET else "")
        if index is None:
            if not (create or (allow_virtual_default and not records
                               and name == DEFAULT_ACCOUNT_NAME)):
                return False
            records.append(_account(dict(values, name=name), name))
        else:
            record = dict(records[index])
            record.update({key: values[key] for key in ACCOUNT_KEYS
                           if key in values})
            records[index] = _account(record, name,
                                      copy_state="state" in values)
        changes = {"accounts": records}
        if active is not _UNSET:
            names = {stored for stored, _source in _named_accounts(records)}
            chosen = str(active or previous_active or "").strip()
            changes["active_account"] = chosen if chosen in names else name
        elif not PREFERENCES.get("active_account"):
            changes["active_account"] = name
        if preferred_formats is not None:
            changes[PREFERRED_FORMATS] = list(preferred_formats)
        # `update` umgeht Calibres committendes `__setitem__`: alle Werte
        # landen in EINEM Schreibvorgang statt halb auf der Platte.
        PREFERENCES.update(changes)
        return _commit()


def save_account(name, values, active=None, preferred_formats=None,
                 create=True):
    """Persist one account without changing any other account's state.

    `preferred_formats` schreibt die globalen Formate im selben Commit mit;
    der Dialog braucht dafür keinen zweiten Schreibaufruf. Mit
    ``create=False`` werden nur bestehende Konten aktualisiert: ein
    verspäteter Hintergrund-Schreibvorgang darf kein gelöschtes Konto
    wieder anlegen.
    """
    return _write_account(
        name, values, active=active,
        preferred_formats=preferred_formats, create=create,
        allow_virtual_default=True)


def _cloud_id(entry):
    """Die tolino-ID eines Eintrags; leer heisst «keine Kopie»."""
    if not isinstance(entry, dict):
        return ""
    return str(entry.get("tolino_id") or "").strip()


def _merged_entry(before, entry, current):
    """Ein Buch feldweise zusammenfuehren: nur eigene Aenderungen setzen.

    Kopiegebundene Felder (Lesestand, Sammlungen, Metadaten-Bestaetigung)
    gelten nur fuer die Kopie, auf die der Eintrag am Ende zeigt. Wechselt
    die tolino-ID, bleibt der gespeicherte Stand der alten Kopie aussen vor
    -- und der eigene ebenfalls, falls der gespeicherte Stand schon auf die
    neue Kopie zeigt. Nur bei gleicher Cloud-ID werden diese Felder
    uebernommen.
    """
    merged = dict(current) if isinstance(current, dict) else {}
    base = before if isinstance(before, dict) else {}
    id_changed = _cloud_id(base) != _cloud_id(entry)
    # Die Kopie, auf die der zusammengefuehrte Eintrag zeigen wird.
    copy_id = _cloud_id(entry) if id_changed else (
        _cloud_id(merged) or _cloud_id(entry))
    if _cloud_id(current) != copy_id:
        # Der gespeicherte Stand gehoert zu einer anderen Cloud-Kopie.
        for field in COPY_BOUND_FIELDS:
            merged.pop(field, None)
    local_copy = _cloud_id(entry) == copy_id
    base_copy = _cloud_id(base) or copy_id
    for field in set(base) | set(entry):
        if field == "tolino_id" or base.get(field) == entry.get(field):
            continue  # lokal unveraendert: der gespeicherte Wert gilt
        if field in COPY_BOUND_FIELDS and not (
                local_copy and base_copy == copy_id):
            # Weder der eigene Wert noch seine Entfernung beschreibt die
            # resultierende Kopie: der gespeicherte Stand bleibt.
            continue
        if field in entry:
            merged[field] = entry[field]
        else:
            merged.pop(field, None)
    # Neue Kopie oder noch unbekannter gespeicherter Eintrag: die tolino-ID
    # gehoert zum Eintrag, nicht zu einer Kopie-Feld-Aenderung. Eine schon
    # gespeicherte ID bleibt stehen, sonst kaeme die eigene Kopie zurueck.
    if id_changed:
        if "tolino_id" in entry:
            merged["tolino_id"] = entry["tolino_id"]
        else:
            merged.pop("tolino_id", None)
    elif merged and "tolino_id" in entry and "tolino_id" not in merged:
        merged["tolino_id"] = entry["tolino_id"]
    return merged


def _merge_state(stored, base, state):
    """Drei-Wege-Merge des Zustands gegen den gespeicherten Stand.

    Nur was sich gegenueber `base` geaendert hat, setzt sich durch; alles
    andere -- auch Felder desselben Buchs -- bleibt, wie es inzwischen
    gespeichert wurde.
    """
    merged = dict(stored)
    for key in set(base) - set(state):
        merged.pop(key, None)
    for key, entry in state.items():
        current = merged.get(key)
        if isinstance(entry, dict):
            entry = _merged_entry(base.get(key), entry, current)
            if current is None and not entry:
                continue  # fremd geloescht und lokal unveraendert
        merged[key] = entry
    return merged


def save_state(account_name, state, base):
    """Zustand eines Kontos sichern: nur Aenderungen gegenueber `base`.

    `base` ist der Ausgangsstand des Aufrufers. Ein anderer Lauf kann
    inzwischen andere Felder desselben Buchs geschrieben haben; gespeichert
    werden deshalb nur geaenderte Felder. Ein hier entfernter Eintrag oder
    ein entferntes Feld verschwindet auch dann, wenn `base` es noch nennt.
    """
    with settings_write_lock():
        if not _reload():
            return False
        source = _account_record(account_name)
        if source is None:
            return False
        stored = load_state(source.get("state"))
        merged = _merge_state(stored, base, state)
        if merged == stored:
            # Nichts geaendert: kein vollstaendiger Schreibvorgang.
            return True
        # Der Stand ist gelesen und zusammengefuehrt: nicht noch einmal
        # einlesen, sonst schriebe der Merge auf einem anderen Stand.
        return _write_account(account_name, {"state": merged}, create=False,
                              allow_virtual_default=True, reload=False)


def _account_record(name):
    """Rohdatensatz eines Kontos aus dem geladenen Stand (ohne Kopie)."""
    for stored, source in _named_accounts(PREFERENCES.get("accounts", None)):
        if stored == name:
            return source
    return None


def account_tokens(account_name):
    """Zugang eines Kontos inkl. Access-Token -- nur fuer Client und Vault.

    Bewusst getrennt von `account_summary`: die Oberflaeche sieht weiterhin
    nur Buchhaendler, Geraete-ID und Refresh-Token.
    """
    with _SETTINGS_LOCK:
        _reload()
        source = _account_record(account_name) or {}
    return {key: source.get(key, DEFAULT_ACCOUNT[key])
            for key in ACCOUNT_KEYS if key != "state"}


def account_by_name(name):
    """Return one account without copying every other account's state."""
    with _SETTINGS_LOCK:
        _reload()
        source = _account_record(name)
    return _account(dict(source, name=name), name) if source is not None else {}


def _update_account(name, values, allow_virtual_default=True):
    """Update one existing account, by default the virtual default account.

    ``allow_virtual_default=False`` fuer Aufrufer, die auch das virtuelle
    Default-Konto nicht anlegen duerfen (etwa das Loeschen eines Tokens).
    """
    return _write_account(
        name, values, create=False,
        allow_virtual_default=allow_virtual_default)


def set_active_account(name):
    """Switch the active account without touching any stored values."""
    with settings_write_lock():
        # Wie bei jedem Schreiben: erst den fremden Stand laden, sonst
        # schreibt der eigene Cache fremde Token weg.
        if not _reload():
            return False
        names = [stored for stored, _ in _named_accounts(
            PREFERENCES.get("accounts", None))]
        if name not in names:
            return False
        # `update` statt `PREFERENCES[...] = ...`: Calibres `__setitem__`
        # committet sofort und am Datei-Lock vorbei.
        PREFERENCES.update({"active_account": name})
        return _commit()


def _rotation_stamp(token, now=None):
    """Zeitpunkt, ab dem die Laufzeit eines neuen Tokens zaehlt.

    ``iat`` nennt die Ausstellung durch den Server und ist damit der
    ehrlichste Startpunkt (ein aus dem Browser uebernommener Token ist schon
    aelter als der Plugin-Lauf). Geglaubt wird er nur, wenn das Alter zur
    Laufzeit des Tokens passt -- sonst ist die lokale Uhr falsch gestellt und
    der Speicherzeitpunkt ist die sichere Naeherung.
    """
    now = time.time() if now is None else now
    issued = _issued_at(token)
    lifetime = _lifetime(token)
    if issued and lifetime and 0 <= now - issued <= lifetime:
        return issued
    return now


def save_credentials(account_name, refresh_token, hardware, partner_id=None,
                     access_token="", access_expires_at=0):
    """Persist a new login: refresh token, hardware ID and detected shop.

    Ein neuer Zugang ersetzt die Sitzung: ohne ``access_token`` wird der
    Token des vorherigen tolino-Kontos geleert. Der Browser-Login reicht den
    Token aus demselben Tausch herein, damit der naechste Zugriff nicht
    sofort ein zweites Mal rotiert. Das aktive Konto bleibt unberührt: ein
    neuer Zugang darf die Auswahl nicht umschalten.
    """
    values = {"refresh_token": refresh_token, "hardware_id": hardware,
              "refresh_rotated_at": _rotation_stamp(refresh_token),
              "access_token": str(access_token or ""),
              "access_expires_at": _expiry(access_expires_at)}
    if partner_id:
        values["partner_id"] = partner_id
    return _update_account(account_name, values)


def save_refresh_token(account_name, token):
    """Einen rotierten Token im Konto sichern; leer loescht nichts.

    Der Client meldet jede Token-Antwort hier; eine Antwort ohne
    `refresh_token` darf den gespeicherten Zugang nicht ausleeren. Ein
    unbekanntes Konto wird nicht angelegt: ein verspaeteter Callback darf
    ein gerade entferntes Konto nicht wieder erzeugen.
    """
    token = str(token or "").strip()
    if token:
        return _update_account(account_name, {
            "refresh_token": token,
            "refresh_rotated_at": _rotation_stamp(token)})
    return False


def _expiry(value):
    """Ablaufzeit als Zahl; unlesbare Werte gelten als «abgelaufen»."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def save_access_token(account_name, token, expires_at):
    """Den Access-Token samt Ablaufzeit sichern.

    Nicht fatal: der Access-Token ist ersetzbar, ein misslungenes Speichern
    kostet beim naechsten Start nur einen Token-Tausch.
    """
    expires = _expiry(expires_at)
    return _update_account(account_name, {
        "access_token": str(token or ""), "access_expires_at": expires})


def clear_refresh_token_if_unchanged(account_name, rejected_token):
    """Nur den wirklich abgelehnten Token loeschen.

    Keep-alive, GUI und eine zweite Calibre-Instanz koennen denselben
    Einmal-Token gleichzeitig einloesen. Verliert diese Anfrage das Rennen,
    antwortet der Server mit ``invalid_grant`` -- ein blindes Loeschen wuerde
    dann den frisch gespeicherten, gueltigen Token des Gewinners mitnehmen
    und eine neue Anmeldung erzwingen. Steht inzwischen ein anderer Token im
    Konto, bleibt er unangetastet.
    """
    rejected = str(rejected_token or "").strip()
    # Vergleich und Loeschen unter beiden Sperren: sonst kann dazwischen genau
    # die Rotation stattfinden, die geschuetzt werden soll -- auch extern.
    with settings_write_lock():
        current = str(account_summary(account_name).get(
            "refresh_token") or "").strip()
        if rejected and current and current != rejected:
            return False
        # Ein entferntes Konto darf ein verspaeteter Callback nicht anlegen.
        # Mit dem Refresh-Token ist auch der Access-Token dieser Sitzung tot.
        return _update_account(account_name, {
            "refresh_token": "", "refresh_rotated_at": 0,
            "access_token": "", "access_expires_at": 0},
            allow_virtual_default=False)


def save_hardware_id(account_name, hardware):
    """Die Geraete-ID im Konto sichern -- die Config ist ihre einzige Quelle."""
    return _update_account(account_name, {"hardware_id": str(hardware or "")})


def account_secrets(account_name):
    """Bekannte Geheimnisse eines Kontos fuer die Log-Redaktion."""
    values = account_tokens(account_name)
    tokens = (str(values.get("refresh_token") or ""),
              str(values.get("access_token") or ""))
    return tuple(token for token in tokens if token)


def remove_account(name):
    """Remove one saved account and select a remaining account."""
    with settings_write_lock():
        if not _reload():
            return False
        raw = PREFERENCES.get("accounts", None)
        named = list(_named_accounts(raw))
        remaining = [(stored, source) for stored, source in named
                     if stored != name]
        if not remaining or len(remaining) == len(named):
            return False
        active = _active_name([{"name": stored} for stored, _ in named])
        PREFERENCES.update({
            "accounts": [source for _stored, source in remaining],
            "active_account": (active if active != name else remaining[0][0]),
        })
        return _commit()

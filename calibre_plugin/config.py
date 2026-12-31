"""Persistent settings and account state for tolino Cloud Sync."""
import contextlib
import copy
import hashlib
import json
import os
import threading
import time
import uuid

from calibre.utils.config import JSONConfig

from .comparison import COPY_BOUND_FIELDS
from .jwt import issued_at as _issued_at
from .library import read_book_states, write_book_states

# Der Namespace bleibt stabil, damit gespeicherte Konten erhalten bleiben.
PREFERENCE_NAMESPACE = "plugins/Tolino Cloud Sync Lite"
PREFERENCES = JSONConfig(PREFERENCE_NAMESPACE)
DEFAULT_ACCOUNT_NAME = "default"
PREFERRED_FORMATS = "preferred_formats"
DEFAULT_ACCOUNT = {
    "name": DEFAULT_ACCOUNT_NAME,
    "partner_id": 1,
    "hardware_id": "",
    "refresh_token": "",
    "refresh_anchor_at": 0,
    "refresh_anchor_basis": "token",
    "refresh_checked_at": 0,
    "access_token": "",
    "access_expires_at": 0,
    "account_id": "",
}
# Konten aus Versionen ohne Konto-ID behalten einen aus dem Namen abgeleiteten
# stabilen Schluessel, damit ihr Bibliotheksstand einmalig umziehen kann.
LEGACY_ACCOUNT_ID_PREFIX = "legacy-"
# Eine Quelle fuer Schluessel und Reihenfolge: kein zweiter Driftpunkt.
ACCOUNT_KEYS = tuple(key for key in DEFAULT_ACCOUNT if key != "name")
_SETTINGS_LOCK = threading.RLock()
_UNSET = object()
# Signatur des zuletzt gelesenen Stands:
# (Pfad, mtime_ns, Groesse, Inode, ctime_ns).
_RELOAD_SIGNATURE = None
# `_SETTINGS_LOCK` gilt nur in diesem Prozess; eine zweite Calibre-Instanz
# kann dieselbe Datei schreiben. Wo verfuegbar, schuetzt eine Dateisperre.
_LOCK_STATE = threading.local()


def _restrict_permissions(path):
    if not path or os.name == "nt": return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _lock_handle(handle):
    if os.name == "nt":
        import msvcrt
        handle.seek(0)
        while True:  # LK_LOCK waere nach zehn Sekunden beendet
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if (getattr(exc, "winerror", None) != 33
                        and exc.errno not in (11, 13, 36)):
                    raise
                time.sleep(0.05)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)


@contextlib.contextmanager
def _settings_file_lock(suffix=".lock"):
    path = getattr(PREFERENCES, "file_path", None)
    lock_path = str(path) + suffix if path else None
    held = getattr(_LOCK_STATE, "held", frozenset())
    if lock_path is not None and lock_path in held:
        yield
        return
    handle = None
    if lock_path is not None:
        try:
            handle = open(lock_path, "a+b")
        except OSError:
            # Keine Sperrdatei (unschreibbares Verzeichnis): best effort.
            handle = None
        if handle is not None:
            _restrict_permissions(lock_path)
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
    _LOCK_STATE.held = (held | {lock_path}) if lock_path else held
    try:
        yield
    finally:
        _LOCK_STATE.held = held
        if handle is not None:
            handle.close()


@contextlib.contextmanager
def settings_write_lock():
    """Kurze Schreibvorgaenge gegen andere Prozesse absichern.

    Reihenfolge: erst Datei-, dann Prozess-Lock. Ein Token-Tausch haelt diese
    Sperre nicht: sein Netzaufruf laeuft unter `token_rotation_lock`, damit
    Schliessen und Kontowechsel nie auf ein Netz warten.
    """
    with _settings_file_lock(), _SETTINGS_LOCK:
        yield


@contextlib.contextmanager
def token_rotation_lock():
    """Eigene Dateisperre fuer einen Token-Tausch -- ohne den Prozess-Lock.

    Ein Tausch laeuft im Netz und kann dutzende Sekunden dauern; die
    Einstellungssperre bleibt deshalb frei und Schreibvorgaenge warten nicht
    auf das Netz. Die eigene Sperrdatei serialisiert weiterhin zwei
    Calibre-Instanzen, die denselben Einmal-Token einloesen wollen.
    """
    with _settings_file_lock(".rotation.lock"):
        yield


def _reload():
    global _RELOAD_SIGNATURE
    with _SETTINGS_LOCK:
        path = getattr(PREFERENCES, "file_path", None)
        if not path: return True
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
        signature = (path, stat.st_mtime_ns, stat.st_size, stat.st_ino, stat.st_ctime_ns)
        if signature == _RELOAD_SIGNATURE: return True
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
def _account(value, fallback_name=DEFAULT_ACCOUNT_NAME):
    source = value if isinstance(value, dict) else {}
    result = dict(DEFAULT_ACCOUNT)
    result.update({key: source[key] for key in ACCOUNT_KEYS if key in source})
    result["name"] = str(source.get("name") or fallback_name).strip() or fallback_name
    # Aeltere Versionen speicherten den Buchzustand global. Er bleibt bis zur
    # einmaligen Uebernahme in die Bibliothek erhalten.
    if "state" in source:
        result["state"] = copy.deepcopy(load_state(source.get("state")))
    return result


def _legacy_account_id(name):
    """Stabiler Schluessel fuer Konten aus Versionen ohne Konto-ID."""
    digest = hashlib.sha256(
        ("tolino-account:" + str(name)).encode("utf-8")).hexdigest()[:16]
    return LEGACY_ACCOUNT_ID_PREFIX + digest


def _state_key(name, source):
    if source is None: return ""
    account_id = str(source.get("account_id") or "").strip()
    return account_id or _legacy_account_id(name)


def _named_accounts(raw):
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
    return [{"name": name,
             "partner_id": source.get("partner_id", 1),
             "hardware_id": source.get("hardware_id", ""),
             "refresh_token": source.get("refresh_token", "")}
            for name, source in _named_accounts(raw)]


def account_summary(name):
    """Nur Name, Zugang und Geräte-ID eines Kontos (ohne Buchzustand)."""
    with _SETTINGS_LOCK:
        _reload()
        return next((item for item in _account_summaries(PREFERENCES.get('accounts', None)) if item['name'] == name), {})


def _active_name(accounts):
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
            if not path or not _reload(): return False
            try:
                with open(str(path), "r+b"): pass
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
    with settings_write_lock():
        name = str(name or "").strip()
        if not name or not isinstance(values, dict): return False
        # Eine zweite Instanz oder der Keep-alive kann inzwischen geschrieben
        # haben; `JSONConfig` schreibt beim Commit seinen ganzen Speicherstand
        # zurueck -- ohne Abgleich loescht der gecachte Stand fremde Token.
        if reload and not _reload(): return False
        raw = PREFERENCES.get("accounts", None)
        records = list(raw) if isinstance(raw, list) else []
        named = list(_named_accounts(records))
        index = next((position for position, (stored, _source) in enumerate(named) if stored == name), None)
        if not records:
            # Frische Installation: `_named_accounts` liefert dann nur das
            # virtuelle Default-Konto ohne Rohdatensatz. Ob es angelegt
            # wird, entscheiden `create`/`allow_virtual_default` unten.
            index = None
        previous_active = (_active_name([{"name": stored} for stored, _ in named]) if active is not _UNSET else "")
        if index is None:
            if not (create or (allow_virtual_default and not records
                               and name == DEFAULT_ACCOUNT_NAME)):
                return False
            created = _account(dict(values, name=name), name)
            if not str(created.get("account_id") or "").strip():
                created["account_id"] = uuid.uuid4().hex
            records.append(created)
        else:
            record = dict(records[index])
            old_token = str(record.get("refresh_token") or "").strip()
            new_token = str(values.get("refresh_token") or "").strip()
            if ("refresh_token" in values and new_token != old_token
                    and "refresh_anchor_at" not in values
                    and "refresh_anchor_basis" not in values):
                record.update({"refresh_anchor_at": 0,
                               "refresh_anchor_basis": "token",
                               "refresh_checked_at": 0})
            record.update({key: values[key] for key in ACCOUNT_KEYS if key in values})
            if 'state' in values:
                record['state'] = values['state']
            if not str(record.get("account_id") or "").strip():
                record["account_id"] = _legacy_account_id(name)
            records[index] = _account(record, name)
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
    if not isinstance(entry, dict): return ""
    return str(entry.get("tolino_id") or "").strip()


def _merged_entry(before, entry, current):
    merged = dict(current) if isinstance(current, dict) else {}
    base = before if isinstance(before, dict) else {}
    id_changed = _cloud_id(base) != _cloud_id(entry)
    # Die Kopie, auf die der zusammengefuehrte Eintrag zeigen wird.
    copy_id = _cloud_id(entry) if id_changed else _cloud_id(merged) or _cloud_id(entry)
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


def _legacy_state(account_name):
    """Alter Buchzustand aus den globalen Einstellungen (nur fuer den Umzug)."""
    with _SETTINGS_LOCK:
        if not _reload(): return {}
        source = _account_record(account_name)
        if source is None: return {}
        return copy.deepcopy(load_state(source.get("state")))


def _forget_legacy_state(account_name):
    """Den alten Buchzustand aus den globalen Einstellungen entfernen."""
    with settings_write_lock():
        if not _reload(): return False
        raw = PREFERENCES.get("accounts", None)
        records = list(raw) if isinstance(raw, list) else []
        named = list(_named_accounts(records))
        changed = False
        for index, (stored, source) in enumerate(named):
            if stored != account_name or not isinstance(source, dict):
                continue
            if "state" not in source:
                return True
            record = dict(source)
            record.pop("state", None)
            records[index] = _account(record, account_name)
            changed = True
        if not changed: return True
        PREFERENCES.update({"accounts": records})
        return _commit()


def account_state_key(account_name):
    """Stabile Konto-ID, unter der der Buchzustand in der Bibliothek liegt."""
    name = str(account_name or "").strip()
    if not name: return ""
    with _SETTINGS_LOCK:
        _reload()
        source = _account_record(name)
    return _state_key(name, source)


def load_book_state(database, account_name):
    """Buchzustand eines Kontos aus der Calibre-Bibliothek laden.

    Liegt dort noch kein Eintrag vor, wird ein alter Stand aus den globalen
    Einstellungen einmalig in die Bibliothek kopiert und erst nach
    erfolgreichem Schreiben dort entfernt. Ein Stand, der in einer alten
    Bibliothek noch unter dem Kontonamen liegt, wandert einmalig zur
    Konto-ID; neue Konten erben ihn nicht.
    """
    name = str(account_name or "").strip()
    if not name: return {}
    key = account_state_key(name)
    if not key: return {}
    states = read_book_states(database)
    stored = states.get(key)
    if (stored is None and key != name and name in states
            and key.startswith(LEGACY_ACCOUNT_ID_PREFIX)):
        migrated = dict(states)
        migrated[key] = migrated.pop(name)
        if not write_book_states(database, migrated):
            raise OSError(
                "Der bisherige Sync-Stand konnte nicht in der "
                "Calibre-Bibliothek auf die Konto-ID umgeschrieben werden.")
        states = migrated
        stored = states.get(key)
    legacy = _legacy_state(name)
    if stored:
        if legacy:
            _forget_legacy_state(name)
        return copy.deepcopy(stored)
    if not legacy:
        return {}
    if not save_book_state(database, name, legacy, {}):
        raise OSError(
            "Der bisherige Sync-Stand konnte nicht in die Calibre-Bibliothek "
            "übernommen werden.")
    _forget_legacy_state(name)
    return copy.deepcopy(legacy)


def save_book_state(database, account_name, state, base):
    """Buchzustand eines Kontos in der Bibliothek sichern.

    Nur Änderungen gegenüber ``base`` werden zusammengeführt; so bleiben
    fremde Änderungen an anderen Feldern desselben Buchs stehen. Gibt
    ``False`` zurück, wenn nicht geschrieben werden kann.
    """
    name = str(account_name or "").strip()
    if not name or not isinstance(state, dict): return False
    with _SETTINGS_LOCK:
        if not _reload(): return False
        source = _account_record(name)
        exists = any(stored == name for stored, _source in _named_accounts(
            PREFERENCES.get("accounts", None)))
        key = _state_key(name, source) if exists else ""
    if not exists or not key: return False
    try:
        states = read_book_states(database)
        stored = states.get(key)
        current = stored if isinstance(stored, dict) else {}
        merged = _merge_state(current, base if isinstance(base, dict) else {}, state)
        if merged == current and (key in states or not merged):
            # Nichts geändert: kein Schreibvorgang in die Bibliothek.
            return True
        if merged:
            states[key] = merged
        else:
            states.pop(key, None)
        return write_book_states(database, states)
    except Exception:
        return False


def forget_book_state(database, account_name, key=None):
    """Buchzustand eines entfernten Kontos aus der Bibliothek löschen."""
    name = str(account_name or "").strip()
    if not name: return False
    state_key = str(key or "").strip() or account_state_key(name)
    try:
        states = read_book_states(database)
        changed = False
        for candidate in {state_key, name} - {""}:
            if candidate in states:
                states.pop(candidate, None)
                changed = True
        if not changed: return True
        return write_book_states(database, states)
    except Exception:
        return False


def _account_record(name):
    for stored, source in _named_accounts(PREFERENCES.get("accounts", None)):
        if stored == name: return source
    return None


def account_tokens(account_name):
    """Zugang eines Kontos inkl. Access-Token -- nur fuer Client und Vault.

    Bewusst getrennt von `account_summary`: die Oberflaeche sieht weiterhin
    nur Buchhaendler, Geraete-ID und Refresh-Token.
    """
    with _SETTINGS_LOCK:
        _reload()
        source = _account_record(account_name) or {}
    return {key: source.get(key, DEFAULT_ACCOUNT[key]) for key in ACCOUNT_KEYS
            if key != 'state'}


def account_by_name(name):
    """Return one account without copying every other account's state."""
    with _SETTINGS_LOCK:
        _reload()
        source = _account_record(name)
    if source is None: return {}
    account = _account(dict(source, name=name), name)
    # Der alte globale Buchzustand wird nur noch fuer den Umzug gelesen.
    account.pop("state", None)
    return account


def _update_account(name, values, allow_virtual_default=True):
    return _write_account(name, values, create=False, allow_virtual_default=allow_virtual_default)


def set_active_account(name):
    """Switch the active account without touching any stored values."""
    with settings_write_lock():
        # Wie bei jedem Schreiben: erst den fremden Stand laden, sonst
        # schreibt der eigene Cache fremde Token weg.
        if not _reload(): return False
        names = [stored for stored, _ in _named_accounts(PREFERENCES.get('accounts', None))]
        if name not in names: return False
        # `update` statt `PREFERENCES[...] = ...`: Calibres `__setitem__`
        # committet sofort und am Datei-Lock vorbei.
        PREFERENCES.update({"active_account": name})
        return _commit()


def _credential_values(refresh_token, hardware, partner_id, access_token,
                       access_expires_at, anchor_basis, anchor_at):
    """Gemeinsame Kontowerte fuer einen neuen Zugang."""
    values = {"refresh_token": refresh_token, "hardware_id": hardware,
              "refresh_anchor_basis": anchor_basis,
              "refresh_anchor_at": anchor_at,
              "refresh_checked_at": 0,
              "access_token": str(access_token or ""),
              "access_expires_at": _expiry(access_expires_at)}
    if partner_id:
        values["partner_id"] = partner_id
    return values


def save_login_credentials(account_name, refresh_token, hardware,
                           partner_id=None, access_token="",
                           access_expires_at=0):
    """Frische Antwort aus Browser-Login oder Token-Tausch speichern.

    Ein neuer Zugang ersetzt die Sitzung: ohne ``access_token`` wird der
    Token des vorherigen tolino-Kontos geleert. Der Browser-Login reicht den
    Token aus demselben Tausch herein, damit der naechste Zugriff nicht
    sofort ein zweites Mal rotiert. Das aktive Konto bleibt unberührt: ein
    neuer Zugang darf die Auswahl nicht umschalten.
    """
    return _update_account(account_name, _credential_values(
        refresh_token, hardware, partner_id, access_token, access_expires_at,
        anchor_basis="local", anchor_at=time.time()))


def save_manual_credentials(account_name, refresh_token, hardware,
                            partner_id=None, access_token="",
                            access_expires_at=0):
    """Vom Nutzer eingetragenen Token speichern; Token-Zeiten zaehlen."""
    return _update_account(account_name, _credential_values(
        refresh_token, hardware, partner_id, access_token, access_expires_at,
        anchor_basis="token", anchor_at=_issued_at(refresh_token) or 0))


def save_refresh_token(account_name, token, previous=None):
    """Einen rotierten Token im Konto sichern; leer loescht nichts.

    Der Client meldet jede Token-Antwort hier; eine Antwort ohne
    `refresh_token` darf den gespeicherten Zugang nicht ausleeren. Ein
    unbekanntes Konto wird nicht angelegt: ein verspaeteter Callback darf
    ein gerade entferntes Konto nicht wieder erzeugen. ``previous`` ist der
    Token, der dafuer eingeloest wurde: Abmelden oder ein neuer Login kann
    ihn waehrend des Netzaufrufs ersetzt haben, dann gewinnt der neuere
    Stand.
    """
    token = str(token or "").strip()
    if not token: return False
    with settings_write_lock():
        if previous is not None:
            current = str(account_summary(account_name).get('refresh_token') or '').strip()
            if current != str(previous).strip(): return False
        return _update_account(account_name, {
            'refresh_token': token,
            'refresh_anchor_basis': 'local',
            'refresh_anchor_at': time.time(),
            'refresh_checked_at': 0})


def _expiry(value):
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
    return _update_account(account_name, {'access_token': str(token or ''), 'access_expires_at': expires})


def mark_refresh_checked(account_name):
    """Erfolgreiche Serverpruefung eines zeitlich unklaren Tokens merken."""
    return _update_account(account_name, {'refresh_checked_at': time.time()})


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
        current = str(account_summary(account_name).get('refresh_token') or '').strip()
        if rejected and current and current != rejected: return False
        # Ein entferntes Konto darf ein verspaeteter Callback nicht anlegen.
        # Mit dem Refresh-Token ist auch der Access-Token dieser Sitzung tot.
        return _update_account(account_name, {
            "refresh_token": "", "refresh_anchor_basis": "token",
            "refresh_anchor_at": 0, "refresh_checked_at": 0,
            "access_token": "", "access_expires_at": 0},
            allow_virtual_default=False)


def save_hardware_id(account_name, hardware):
    """Die Geraete-ID im Konto sichern -- die Config ist ihre einzige Quelle."""
    return _update_account(account_name, {"hardware_id": str(hardware or "")})


def account_secrets(account_name):
    """Bekannte Geheimnisse eines Kontos fuer die Log-Redaktion."""
    values = account_tokens(account_name)
    tokens = (str(values.get('refresh_token') or ''), str(values.get('access_token') or ''))
    return tuple(token for token in tokens if token)


COLUMNS_HINT_KEY = "columns_hint_shown"


def columns_hint_pending():
    """True, solange der einmalige Hinweis zu den Calibre-Spalten fehlt."""
    with _SETTINGS_LOCK:
        if not _reload(): return False
        return not bool(PREFERENCES.get(COLUMNS_HINT_KEY, False))


def remember_columns_hint():
    """Den einmaligen Hinweis zu den Calibre-Spalten dauerhaft ausblenden."""
    with settings_write_lock():
        if not _reload(): return False
        previous = PREFERENCES.get(COLUMNS_HINT_KEY, None)
        PREFERENCES.update({COLUMNS_HINT_KEY: True})
        if _commit(): return True
        if previous is None:
            dict.pop(PREFERENCES, COLUMNS_HINT_KEY, None)
        else:
            dict.__setitem__(PREFERENCES, COLUMNS_HINT_KEY, previous)
        return False


def remove_account(name):
    """Remove one saved account and select a remaining account."""
    with settings_write_lock():
        if not _reload(): return False
        raw = PREFERENCES.get("accounts", None)
        named = list(_named_accounts(raw))
        remaining = [(stored, source) for stored, source in named if stored != name]
        if not remaining or len(remaining) == len(named): return False
        active = _active_name([{"name": stored} for stored, _ in named])
        PREFERENCES.update({
            "accounts": [source for _stored, source in remaining],
            "active_account": (active if active != name else remaining[0][0]),
        })
        return _commit()

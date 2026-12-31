"""Serialize single-use refresh-token grants through one shared vault.

Zugangsdaten haben genau eine Quelle: das Konto in der Config. Der Vault
liest Token und Geraete-ID unter seinem Lock und schreibt Rotationen
sofort zurueck; niemand sonst haelt eine zweite Kopie.
"""
import contextlib
import threading
import time
from typing import NamedTuple, Optional

from .config import (account_secrets, account_tokens,
                     clear_refresh_token_if_unchanged, save_access_token,
                     save_hardware_id, save_refresh_token, settings,
                     settings_writable, token_rotation_lock)
from .errors import SETTINGS_WRITE_DETAIL
from .jwt import (expires_at as token_expires_at,
                  issued_at as token_issued_at, lifetime_seconds)
from .tolino import (BUSY_MESSAGE, RELOGIN, TolinoAuthError, TolinoClient,
                     TolinoError, log_info, log_warning,
                     normalize_refresh_token, sanitize_error)

# Der Keep-alive folgt der Laufzeit des Refresh-Tokens: ein Fuenftel Vorlauf,
# mindestens zwei Minuten, und nicht oefter als alle fuenf Minuten.
KEEPALIVE_MIN_DELAY = 5 * 60
REFRESH_MARGIN_MIN = 120
REFRESH_MARGIN_FRACTION = 0.2


class TokenState(NamedTuple):
    """Gemeinsamer Zustand fuer Status, Anzeige und Keep-alive."""
    has_token: bool = False
    expires_at: Optional[float] = None
    renew_at: Optional[float] = None
    due_in: Optional[float] = None
    expired: bool = False
    lifetime: Optional[float] = None
    needs_check: bool = False


def _lock_busy(exc):
    return isinstance(exc, TolinoAuthError) and exc.code == "S91"


def _seconds(value):
    try:
        return max(0.0, float(value or 0))
    except (TypeError, ValueError):
        return 0.0


def _renew_time(anchor, lifetime):
    if not (anchor and lifetime):
        return None
    margin = max(REFRESH_MARGIN_MIN, lifetime * REFRESH_MARGIN_FRACTION)
    return anchor + lifetime - margin


def refresh_token_state(account_name, now=None):
    """Ablauf, geplante Erneuerung und Fälligkeit des Refresh-Tokens.

    Ein Lesezugriff liefert den Zustand für Status, Anzeige und Keep-alive.
    Fehlt bei älteren Konten der Rotationsstempel, dient ``iat`` aus dem
    Token als Ausgangszeit. ``None`` heisst unbekannt.

    Der Anker ist explizit: ``refresh_anchor_basis='local'`` nutzt den
    lokalen Empfangszeitpunkt fuer frische Antworten, ``'token'`` die
    Token-Zeiten fuer manuelle Eingaben. Alte Konten ohne Basis nutzen
    ``refresh_rotated_at`` oder ``iat``; ein roh abgelaufener Legacy-Wert
    ohne Anker wird nicht hart gesperrt, sondern als ``needs_check``
    markiert.
    """
    now = time.time() if now is None else now
    values = account_tokens(account_name)
    token = normalize_refresh_token(values.get("refresh_token"))
    if not token:
        return TokenState()
    lifetime = lifetime_seconds(token)
    claim_expiry = token_expires_at(token)
    issued = token_issued_at(token) or 0.0
    basis = str(values.get("refresh_anchor_basis") or "")
    anchor = _seconds(values.get("refresh_anchor_at"))
    rotated = _seconds(values.get("refresh_rotated_at"))
    checked = _seconds(values.get("refresh_checked_at"))
    expires = None
    needs_check = False
    if basis == "local":
        if lifetime and anchor:
            expires = anchor + lifetime
        elif claim_expiry is not None and anchor and claim_expiry > anchor:
            expires = claim_expiry
        else:
            needs_check = not checked
        renew_at = _renew_time(anchor, lifetime)
    elif basis == "token":
        anchor = anchor or issued
        if claim_expiry is not None:
            expires = claim_expiry
        elif lifetime and anchor:
            expires = anchor + lifetime
        renew_at = _renew_time(anchor, lifetime)
    else:
        anchor = rotated or issued
        ambiguous = (not rotated and claim_expiry is not None
                     and claim_expiry <= now)
        if ambiguous:
            needs_check = not checked
        elif claim_expiry is not None:
            expires = claim_expiry
        elif lifetime and anchor:
            expires = anchor + lifetime
        renew_at = None if needs_check else _renew_time(anchor, lifetime)
    expired = expires is not None and expires <= now
    if expired:
        due = 0.0
    elif renew_at is None:
        due = None
    else:
        due = max(0.0, renew_at - now)
    return TokenState(has_token=True, expires_at=expires, renew_at=renew_at,
                      due_in=due, expired=expired, lifetime=lifetime,
                      needs_check=needs_check)


def _require_savable_rotation():
    if settings_writable(): return
    raise TolinoError(
        "Die Einstellungen sind nicht beschreibbar; der Zugang "
        "wird nicht erneuert.",
        short="Die Einstellungen konnten nicht gespeichert werden. " + RELOGIN,
        detail="Token-Tausch ohne speicherbare Rotation abgelehnt.")


class TokenVault:
    """Read stored credentials and rotate their token under one lock."""

    def __init__(self):
        self._lock = threading.Lock()

    def login(self, account_name, partner_id=None, lock_timeout=5,
              force=False):
        """Login-Client; der Shop steht im Konto (``partner_id`` nur als Ersatz).

        Vault- und Dateisperre halten Tausch und Speichern zusammen -- auch
        gegenueber einer zweiten Calibre-Instanz. Der Prozess-Lock bleibt
        frei, damit Lesezugriffe der Oberflaeche waehrend des Netzaufrufs
        nicht warten. Ein noch gueltiger Access-Token beendet den Aufruf,
        ohne die Einstellungen zu brauchen; ``force`` erzwingt dagegen den
        Tausch des Refresh-Tokens (Keep-alive).
        """
        with self._held_lock(lock_timeout), token_rotation_lock():
            values = self._stored_credentials(account_name)
            client = TolinoClient(
                partner_id or values["partner_id"], values["hardware_id"],
                values["refresh_token"],
                token_callback=lambda token, previous: save_refresh_token(
                    account_name, token, previous),
                hardware_callback=lambda hardware: save_hardware_id(
                    account_name, hardware),
                # Ein noch gueltiger Access-Token erspart den Tausch -- und
                # damit eine Rotation des Einmal-Tokens.
                access=values["access_token"],
                access_expires_at=values["access_expires_at"],
                access_callback=lambda token, expires: save_access_token(
                    account_name, token, expires),
                # Der eine Weg zum gespeicherten Token: auch beim ersten
                # Tausch sichtbar, damit ein parallel rotierter Token nicht
                # als abgelehnt geloescht wird. Liest ohne Vault-Lock, weil
                # `relogin()` ihn bereits haelt.
                stored_token_callback=lambda: account_tokens(
                    account_name).get("refresh_token"))
            client.rotation_guard = _require_savable_rotation
            # Nur der tatsaechlich eingeloeste Token darf verschwinden: ein
            # paralleler Refresh (Keep-alive, zweite Instanz) oder ein
            # `relogin()` kann inzwischen einen anderen gespeichert haben.
            client.token_rejected_callback = lambda rejected: clear_refresh_token_if_unchanged(account_name, rejected)
            if not values["hardware_id"] and not save_hardware_id(
                    account_name, client.hardware):
                # Die erzeugte ID gehoert ins Konto, sonst wechselt sie je Lauf
                # und tolino zaehlt jedes Mal ein neues Geraet.
                raise TolinoError(
                    "Die Geräte-ID konnte nicht gespeichert werden. Ohne sie "
                    "gilt jeder Lauf als neues Gerät; bitte die "
                    "Einstellungsdatei prüfen und erneut anmelden.",
                    short="Die Geräte-ID konnte nicht gespeichert werden.",
                    detail=SETTINGS_WRITE_DETAIL)
            # Erst anmelden, dann den Vault einhaengen: `login()` wuerde
            # sonst ueber `relogin()` den bereits gehaltenen Lock anfordern.
            client.login(force=force)
            client.account_name = account_name
            client.token_vault = self
        return client

    @contextlib.contextmanager
    def _held_lock(self, timeout):
        if not self._lock.acquire(timeout=max(0, timeout)):
            raise TolinoAuthError(BUSY_MESSAGE, code="S91")
        try:
            yield
        finally:
            self._lock.release()

    @staticmethod
    def _stored_credentials(account_name):
        account = account_tokens(account_name) or {}
        refresh = normalize_refresh_token(account.get("refresh_token"))
        if not refresh: raise TolinoAuthError('Noch nicht angemeldet. ' + RELOGIN, code='A01')
        partner = account.get("partner_id")
        try:
            partner = 1 if partner is None else int(partner)
        except (TypeError, ValueError):
            partner = 0
        return {"refresh_token": refresh,
                "hardware_id": str(account.get("hardware_id") or ""),
                "partner_id": partner,
                "access_token": str(account.get("access_token") or ""),
                "access_expires_at": _seconds(account.get("access_expires_at"))}

    def relogin(self, client, timeout=30):
        """Refresh once under the shared lock using the freshest saved token.

        Der Keep-alive haelt den Lock ueber den Netzaufruf und dessen
        WAF-Retries. Ein Sync, der waehrenddessen neu anmelden muss, wartet
        besser kurz, statt mit S91 fatal abzubrechen. Derselbe Lock gilt fuer
        die zweite Calibre-Instanz.
        """
        with self._held_lock(timeout), token_rotation_lock():
            values = self._stored_credentials(client.account_name)
            if values["partner_id"] != client.partner_id:
                # Der gespeicherte Token gilt fuer den Buchhaendler des
                # Kontos. Ein Client fuer einen anderen Shop darf ihn nicht
                # einloesen: der Server lehnte ihn ab und der Vault loeschte
                # einen gueltigen Token.
                raise TolinoAuthError(
                    "Das gespeicherte Konto gehoert zu einem anderen "
                    "Buchhändler (Partner %s statt %s). "
                    % (values["partner_id"], client.partner_id) + RELOGIN,
                    code="A01",
                    short="Die Anmeldung gehört zu einem anderen Buchhändler.",
                    detail="Bitte mit dem hinterlegten Buchhändler anmelden.")
            client.refresh = values["refresh_token"]
            client.hardware = values["hardware_id"] or client.hardware
            client.rotation_guard = _require_savable_rotation
            # `_login()` meldet den neuen Token ueber den Callback, der ihn
            # bereits persistiert -- kein zweites Speichern hier.
            return client._login()

    def due_in(self, account_name):
        """Sekunden bis zur naechsten Erneuerung; None heisst unbekannt.

        Nur die Laufzeit des Refresh-Tokens zaehlt: ein Fuenftel Vorlauf.
        Frische Antworten nutzen den lokalen Empfangszeitpunkt als Anker,
        manuelle und alte Konten die Token-Zeiten. Der Access-Token ist
        Wegwerfware und wird erst bei Bedarf getauscht.
        """
        return refresh_token_state(account_name).due_in

    def next_delay(self, default):
        """Wartezeit bis zur naechsten Runde (5 min bis ``default``)."""
        try:
            accounts = settings()["accounts"]
        except Exception:
            return default
        delays = []
        for account in accounts:
            if not normalize_refresh_token(account.get("refresh_token")): continue
            due = self.due_in(str(account.get("name") or ""))
            if due is not None:
                delays.append(due)
        if not delays: return default
        return max(KEEPALIVE_MIN_DELAY, min(default, min(delays)))

    def keepalive_refresh(self, only_due=False):
        """Refresh saved accounts; return (rotated, failed).

        ``failed`` zaehlt Konten, deren Rotation nicht moeglich war -- ein
        Aufrufer ohne offenes Calibre (``tools/token_refresh.py``) kann so
        mit einem Exit-Code melden, dass etwas nicht stimmt. Mit ``only_due``
        bleiben Konten aus, deren Token noch lange gilt oder deren
        Refresh-Token-Laufzeit unbekannt ist: jede Rotation ist ein
        Einmal-Tausch und soll nur passieren, wenn die Laufzeit es verlangt.
        Ein faelliges Konto wird auch dann getauscht, wenn sein Access-Token
        noch gilt -- sonst liefe der Refresh-Token ab.
        """
        if not settings_writable():
            # Ein Token, dessen Rotation nicht gespeichert werden kann, waere
            # verbrannt: lieber gar nicht erst einloesen.
            log_warning('Tolino-Keep-alive: Einstellungen sind nicht speicherbar; es wird nichts erneuert.')
            return 0, 1
        try:
            accounts = settings()["accounts"]
        except Exception:
            log_warning('Tolino-Keep-alive: Einstellungen konnten nicht gelesen werden.')
            return 0, 1
        rotated = failed = 0
        for account in accounts:
            name = str(account.get("name") or "")
            # Dieselbe Normalisierung wie im Login: was danach leer ist,
            # waere ohnehin ein «nicht angemeldet».
            if not name or not normalize_refresh_token(
                    account.get("refresh_token")):
                continue
            if only_due:
                due = self.due_in(name)
                # Unbekannte Laufzeit ist kein Fälligkeitstermin: der
                # Access-Token allein loest keine Rotation mehr aus.
                if due is None or due > 0: continue
            try:
                self.login(name, lock_timeout=0, force=True)
                rotated += 1
            except Exception as exc:
                # Ein belegter Lock ist kein Fehler -- nächste Runde.
                if _lock_busy(exc): continue
                failed += 1
                log_warning('Tolino-Keep-alive fehlgeschlagen (%s): %s' % (name, sanitize_error(exc, account_secrets(name))))
        if rotated:
            log_info('Tolino-Keep-alive: %d %s erneuert.' % (rotated, 'Konto' if rotated == 1 else 'Konten'))
        # Kein Token zurueckgeben: der Wert ist ein Geheimnis und wird nur
        # zum Speichern durch den Client-Callback gebraucht.
        return rotated, failed

TOKEN_VAULT = TokenVault()
_KEEPALIVE_THREAD = None
_KEEPALIVE_STOP = None
_KEEPALIVE_LOCK = threading.Lock()


def start_token_keepalive(interval=45 * 60):
    """Rotate saved refresh tokens as their own lifetime requires.

    ``interval`` ist die Obergrenze zwischen zwei Runden; gearbeitet wird
    frueher, wenn die Laufzeit des Tokens es verlangt. Die erste Runde laeuft
    sofort: nach Tagen ohne Calibre ist der gespeicherte Zugang oft faellig.
    """
    global _KEEPALIVE_THREAD, _KEEPALIVE_STOP
    cap = max(60, interval)
    with _KEEPALIVE_LOCK:
        if _KEEPALIVE_THREAD is not None and _KEEPALIVE_THREAD.is_alive(): return None
        # Jeder Lauf bekommt sein eigenes Stop-Event; ein alter Thread kann
        # einen Neustart damit nicht versehentlich wieder aktivieren.
        stop = threading.Event()

        def loop():
            TOKEN_VAULT.keepalive_refresh(only_due=True)
            while not stop.wait(TOKEN_VAULT.next_delay(cap)):
                TOKEN_VAULT.keepalive_refresh(only_due=True)

        thread = threading.Thread(target=loop, name='tolino-token-keepalive', daemon=True)
        _KEEPALIVE_THREAD, _KEEPALIVE_STOP = thread, stop
        thread.start()
    log_info("Tolino-Keep-alive gestartet: nächste Runde nach der Laufzeit "
             "des Tokens (spätestens alle %d Minuten)." % (cap // 60))
    return thread


def stop_token_keepalive(timeout=2):
    """Keep-alive-Schleife anhalten -- aus dem Shutdown des Plugins.

    Ein Thread, der nach dem Timeout noch in einer Netzwerkoperation steckt,
    bleibt referenziert; solange er lebt, startet kein zweiter Keep-alive.
    """
    global _KEEPALIVE_THREAD, _KEEPALIVE_STOP
    with _KEEPALIVE_LOCK:
        thread, stop = _KEEPALIVE_THREAD, _KEEPALIVE_STOP
        if thread is None: return True
        stop.set()
        if thread.is_alive():
            thread.join(timeout=max(0.1, timeout))
        if thread.is_alive(): return False
        _KEEPALIVE_THREAD = _KEEPALIVE_STOP = None
        return True


def check_stored_login(account_name, partner_id=None, lock_timeout=5):
    """Check one saved account through the shared refresh-token lock.

    Nur eine echte Ablehnung des Zugangs ist ``invalid``. Ein Netz-, Server-
    oder Einstellungsfehler ist ``error``: er darf kein Anmeldefenster öffnen,
    denn ein neuer Login würde das Problem nicht beheben.
    """
    try:
        client = TOKEN_VAULT.login(account_name, partner_id, lock_timeout)
        # Ein echter Serverkontakt: nur so faellt ein widerrufener Zugang
        # auf, dessen Access-Token lokal noch als gueltig gilt.
        client.probe_session()
        return "valid", ""
    except Exception as exc:
        if _lock_busy(exc): return "busy", ""
        status = "invalid" if isinstance(exc, TolinoAuthError) else "error"
        return status, sanitize_error(exc, account_secrets(account_name))

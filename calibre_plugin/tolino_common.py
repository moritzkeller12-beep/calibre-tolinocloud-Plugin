"""Protokoll-, Token- und Fehlerhelfer des tolino-Clients."""
import json
import re
import time
import traceback
import uuid

from .errors import TolinoApiError, TolinoError
from .jwt import (CLOCK_SKEW_TOLERANCE, expires_at as token_expires_at,
                  issued_at as token_issued_at)

# Gueltigkeitsvorlauf: ein Zehntel der Laufzeit, zwischen 30 s und 5 min.
_ACCESS_MARGIN_MIN = 30
_ACCESS_MARGIN_MAX = 300


def report_error(exc, context="", secrets=()):
    """Loggt Code, Text und Detail (ohne Token); gibt die Nutzermeldung zurück.

    Rückgabe: genau eine Zeile, «Kurztext (Code A01)». Der Dialog bekommt
    nur diese Zeile; alles Weitere (Serverantwort, Traceback, Ursachenkette)
    steht im Calibre-Log.
    """
    if isinstance(exc, TolinoError):
        code, shown = exc.code, exc.short or str(exc)
        detail = ' | '.join((x for x in (str(exc) if exc.short else '', exc.detail) if x))
    else:
        code = "E99"
        shown = "Unerwarteter Fehler: %s" % str(exc)[:150]
        detail = type(exc).__name__
    shown = sanitize_error(shown, secrets)
    line = "[%s] %s" % (code, shown)
    if detail:
        line += " | " + sanitize_error(detail, secrets)
    if context:
        line += " (%s)" % context
    log_warning("tolino-Fehler " + line)
    # Die Exception selbst formatieren: so landet auch die Kette
    # «Ursache -> Folgefehler» im Log, nicht nur der aktuelle Fehler.
    if (exc.__traceback__ is not None or exc.__cause__ is not None
            or exc.__context__ is not None):
        trace = ''.join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        log_warning("Tolino-Details " + sanitize_error(trace, secrets))
    return "%s (Code %s)" % (shown, code)


def _log(message, method):
    try:
        from calibre.utils.logging import default_log
        getattr(default_log, method)(str(message))
    except Exception:
        pass


def log_info(message):
    """Betriebsmeldung (Keep-alive gestartet/erneuert) ins Calibre-Log."""
    _log(message, "info")


def log_warning(message):
    """Warnung ins Calibre-Log."""
    _log(message, "warn")


_JWT_PATTERN = re.compile('\\beyJ[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]+\\.[A-Za-z0-9_-]*')
_BEARER_PATTERN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


_CREDENTIAL_ASSIGNMENT = re.compile(
    r"(?i)\b(access[_-]?token|refresh[_-]?token|authorization|"
    r"t_auth_token|password|secret)\b\s*[:=]\s*"
    r"(?:Bearer\s+)?(?:\"[^\"]*\"|'[^']*'|[^,\s;}&]+)"
)


def sanitize_error(value, secrets=()):
    """Remove configured credentials and token-shaped values from any text."""
    text = str(value)
    candidates = set()
    for secret in secrets:
        if secret is None: continue
        raw = str(secret)
        trimmed = raw.strip()
        if trimmed:
            candidates.update((raw, trimmed, '"' + trimmed + '"', "'" + trimmed + "'"))
            if len(trimmed) >= 2 and trimmed[0] == trimmed[-1] and trimmed[0] in "\"'":
                normalized = trimmed[1:-1].strip()
                candidates.update((normalized, '"' + normalized + '"', "'" + normalized + "'"))
    for secret in sorted(candidates, key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    text = _CREDENTIAL_ASSIGNMENT.sub(lambda match: '%s=[REDACTED]' % match.group(1), text)
    text = _BEARER_PATTERN.sub("Bearer [REDACTED]", text)
    return _JWT_PATTERN.sub("[REDACTED]", text)


def normalize_refresh_token(value):
    """Normalize a token copied from a browser field without exposing it."""
    text = "" if value is None else str(value).strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


def hardware_id():
    """Return a fresh hardware ID in the web reader's UUID format."""
    return str(uuid.uuid4())


def normalize_hardware_id(value):
    """Bring a hardware ID into the web reader's 8-4-4-4-12 UUID shape."""
    text = str(value or "").strip()
    if not text: return ""
    compact = text.replace("-", "")
    if re.fullmatch(r"[0-9a-fA-F]{32}", compact): return str(uuid.UUID(hex=compact))
    return text


def _access_deadline(access_token, lifetime, now=None):
    now = time.time() if now is None else now
    lifetime = max(0, int(lifetime or 0))
    margin = min(_ACCESS_MARGIN_MAX, max(_ACCESS_MARGIN_MIN, (lifetime or 3600) // 10))
    deadline = now + max(0, lifetime - margin)
    issued, claim = token_issued_at(access_token), token_expires_at(access_token)
    if claim is None: return deadline
    if issued is not None and abs(issued - now) > CLOCK_SKEW_TOLERANCE:
        log_warning('Tolino-Zugang: die Uhr weicht von den Token-Zeiten ab; die Gültigkeit wird relativ gerechnet.')
        return deadline
    return min(deadline, claim - margin)


def _http_error_detail(raw_detail):
    detail = raw_detail
    try:
        payload = json.loads(raw_detail)
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        detail = {key: payload[key] for key in ('error', 'error_description', 'message') if key in payload}
        response_info = payload.get("ResponseInfo")
        if isinstance(response_info, dict) and response_info.get("message"):
            detail.setdefault("message", str(response_info["message"])[:300])
        detail = json.dumps(detail, ensure_ascii=False, sort_keys=True)
    return detail


def _plain_error_text(text):
    """Entfernt HTML-Gerüst aus einer Fehlerantwort für den Nutzertext.

    `last_error_text` bleibt unverändert: die WAF-Erkennung prüft dort auf
    Marker wie «<!doctype html». Nur die Meldung an der Oberfläche wird
    lesbar gemacht.
    """
    plain = re.sub(r"<[^>]+>", " ", str(text or ""))
    plain = re.sub(r"\s+", " ", plain).strip()
    return plain or "keine Details"


def _n02(message, short, detail=""):
    return TolinoApiError(message, code="N02", short=short, detail=detail)


def _invalid_token(detail):
    return _n02('Ungültige Anmelde-Antwort.', 'tolino hat keine gültige Anmeldung geliefert.', detail)


def _persist_callback(callback, secrets, *args):
    try: return callback(*args), None
    except Exception as exc: return False, sanitize_error(exc, secrets)

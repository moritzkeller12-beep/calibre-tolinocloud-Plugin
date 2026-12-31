"""Status- und Anzeigeableitung fuer den Refresh-Token.

Reine Text- und Zustandslogik ohne Qt, damit Dashboard und Tests dieselbe
Quelle fuer Status, Ablauf und geplante Erneuerung nutzen.
"""
import time

# Statuszeile nach einem abgelehnten Zugang (A01/B01/B02).
EXPIRED_LOGIN_STATUS = "Anmeldung abgelaufen – bitte neu anmelden."
CHECK_STATUS = "Anmeldung prüfen – bitte Verbindung prüfen."
LOGGED_IN_STATUS = "Angemeldet."
LOGGED_OUT_STATUS = "Nicht angemeldet."
IDLE_STATUS_TEXTS = (LOGGED_IN_STATUS, EXPIRED_LOGIN_STATUS,
                     CHECK_STATUS, LOGGED_OUT_STATUS)
EXPIRY_WARNING_SECONDS = 7 * 24 * 60 * 60


def format_moment(timestamp):
    """Zeitpunkt in der lokalen Zeitzone fuer die Anzeige formatieren."""
    try:
        return time.strftime('%d.%m.%Y, %H:%M', time.localtime(timestamp))
    except (OverflowError, OSError, ValueError):
        return "unbekannt"


def logged_in(state, typed):
    """Vergleich nur mit gespeichertem, nicht abgelaufenem Zugang erlauben."""
    return typed or (state.has_token and not state.expired)


def idle_status(state, typed):
    """Statuszeile im Ruhezustand aus demselben Token-Zustand."""
    if typed or (state.has_token and not state.expired and not state.needs_check):
        return LOGGED_IN_STATUS
    if not state.has_token:
        return LOGGED_OUT_STATUS
    return EXPIRED_LOGIN_STATUS if state.expired else CHECK_STATUS


def token_info_text(state, now):
    """Anzeigetext zu Ablauf und geplanter Erneuerung; leer ohne Token."""
    if not state or not state.has_token:
        return ""
    expires_at = state.expires_at
    renew_at = state.renew_at
    expired = state.expired
    near = False
    if expires_at is not None:
        warning_seconds = EXPIRY_WARNING_SECONDS
        if state.lifetime:
            warning_seconds = min(EXPIRY_WARNING_SECONDS,
                                  max(60.0, state.lifetime * 0.25))
        near = expires_at - now <= warning_seconds
    automatic = renew_at is not None and now < renew_at
    if expires_at is None:
        expiry = "unbekannt"
    else:
        expiry = format_moment(expires_at)
        if expired:
            expiry += " (abgelaufen)"
        elif near:
            expiry += (" (Erneuerung geplant)" if automatic
                       else " (läuft bald ab)")
    if expired:
        renewal = "nicht mehr möglich (Refresh-Token abgelaufen)"
    elif renew_at is None:
        renewal = "nicht planbar (Laufzeit unbekannt)"
    elif renew_at <= now:
        renewal = "jetzt fällig"
    else:
        renewal = format_moment(renew_at)
    lines = ["Ablauf des Refresh-Tokens: %s" % expiry,
             "Nächste geplante Erneuerung: %s" % renewal]
    if not expired and state.needs_check:
        lines.append("Hinweis: Die Gültigkeit des Tokens ist zeitlich unklar; "
                     "bitte die Verbindung prüfen.")
    elif not expired and renew_at is None:
        lines.append("Hinweis: Es ist keine geplante Erneuerung möglich; "
                     "bitte den Zugang bei Bedarf neu anmelden.")
    return "\n".join(lines)

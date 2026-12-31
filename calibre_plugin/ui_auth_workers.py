"""Authentication and small asynchronous UI workers."""
from qt.core import QObject, pyqtSignal
from .browser_login import LOGIN_TIMEOUT, grab_live_refresh
from .config import save_login_credentials
from .errors import SETTINGS_WRITE_DETAIL, TolinoError
from .token_vault import check_stored_login
from .tolino import report_error


class BrowserLoginWorker(QObject):
    """Runs the browser login off the GUI thread (it polls for minutes)."""
    completed = pyqtSignal(object)
    failed = pyqtSignal(object)
    progress = pyqtSignal(str)

    def __init__(self, account_name, hardware):
        QObject.__init__(self)
        self.account_name, self.hardware = account_name, hardware

    def run(self):
        try:
            (refresh, hardware, partner_id, access,
             expires_at) = grab_live_refresh(
                self.hardware, timeout=LOGIN_TIMEOUT,
                progress=self.progress.emit)
            # Vor dem Signal speichern: das Dashboard darf vorher schliessen,
            # ohne dass der Single-Use-Token verloren geht; ``False`` = Fehler.
            try:
                stored = save_login_credentials(
                    self.account_name, refresh, hardware, partner_id, access,
                    expires_at)
            except OSError:
                # Ein E/A-Fehler ist derselbe Fall wie ``False``: kein roher
                # OSError im Anmeldefenster.
                stored = False
            if stored is False:
                # Ein lokaler Persistenzfehler ist keine abgelehnte
                # Anmeldung; die Oberfläche soll die Ursache nennen.
                raise TolinoError(
                    "Die Anmeldung konnte nicht gespeichert werden.",
                    short="Die Anmeldung konnte nicht gespeichert werden.",
                    detail=SETTINGS_WRITE_DETAIL)
        except Exception as exc:
            self.failed.emit(exc)
            return
        self.completed.emit(hardware)


class SessionCheckWorker(QObject):
    """Check a saved login outside the GUI thread."""
    valid = pyqtSignal()
    invalid = pyqtSignal(str)
    busy = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, context):
        QObject.__init__(self)
        self.context = context

    def run(self):
        try:
            status, detail = check_stored_login(self.context.account_name)
        except Exception as exc:
            self.error.emit(report_error(exc, 'Zugangsprüfung', self.context.secrets()))
            return
        if status == "valid":
            self.valid.emit()
        elif status == "busy":
            self.busy.emit(detail)
        elif status == "invalid":
            self.invalid.emit(detail)
        else:
            self.error.emit(detail)

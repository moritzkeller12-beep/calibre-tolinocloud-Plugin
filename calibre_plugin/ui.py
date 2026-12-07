"""Calibre-Einstieg; die Oberfläche wird erst beim Öffnen geladen."""

from calibre.gui2.actions import InterfaceAction


class TolinoSyncAction(InterfaceAction):
    name = "Tolino Cloud Sync"
    action_spec = ("tolino Cloud Sync", None, "tolino Cloud Sync öffnen", None)

    def genesis(self):
        self.qaction.triggered.connect(self.show_dashboard)
        icon = self._toolbar_icon()
        if icon is not None and not icon.isNull():
            self.qaction.setIcon(icon)
        # The keep-alive rotates the stored token periodically while Calibre
        # runs, so an adopted token survives between syncs.
        try:
            from .token_vault import start_token_keepalive
            start_token_keepalive()
        except Exception as exc:
            # Keep-alive must never break plugin loading, but a silent failure
            # makes a missing token rotation impossible to diagnose.
            from .tolino import log_warning
            log_warning('Tolino-Keep-alive konnte nicht gestartet werden: %s' % exc)

    def shutting_down(self):
        """Calibre beendet sich -- der dokumentierte Rückruf der Action.

        Calibre prüft beim Herunterfahren auf laufende Threads, deshalb muss
        der Keep-alive hier enden und nicht erst in einem atexit-Haken.
        """
        try:
            from .token_vault import stop_token_keepalive
            stop_token_keepalive()
        except Exception as exc:
            # Der Shutdown darf nie an der Aufräumung scheitern.
            from .tolino import log_warning
            log_warning('Tolino-Keep-alive konnte nicht beendet werden: %s' % exc)
        super().shutting_down()

    def show_dashboard(self):
        from .ui_dashboard import SyncDashboard
        from .tolino import log_info, log_warning
        # Eine Zeile pro Weg: damit laesst sich Oeffnen und Schliessen im
        # Log eines echten Calibre-Laufs belegen (INST-2).
        log_info('tolino Cloud Sync: Dashboard wird geoeffnet.')
        try:
            dialog = SyncDashboard(self.gui)
        except Exception as exc:
            log_warning('tolino Cloud Sync: Dashboard konnte nicht geoeffnet werden: %s' % exc)
            raise
        try:
            dialog.exec()
        except Exception as exc:
            log_warning('tolino Cloud Sync: Dashboard-Fehler: %s' % exc)
            raise
        finally:
            log_info('tolino Cloud Sync: Dashboard geschlossen.')
            # Sonst bleibt der Dialog samt Widgets als Kind bestehen.
            dialog.deleteLater()

    def _toolbar_icon(self):
        from qt.core import QIcon, QPixmap
        resources = self.load_resources(["images/tolino_cloud_sync.png"])
        data = resources.get("images/tolino_cloud_sync.png")
        if not data: return None
        pixmap = QPixmap()
        if not pixmap.loadFromData(data): return None
        return QIcon(pixmap)

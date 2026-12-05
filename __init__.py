# Ohne Calibre (Metadaten-Test via runpy) gibt es customize nicht.
try:
    from calibre.customize import InterfaceActionBase
except ImportError:
    InterfaceActionBase = object


try:
    from .version import PLUGIN_VERSION
except ImportError:  # Metadaten-Test via runpy: kein Paketkontext
    from calibre_plugin.version import PLUGIN_VERSION

# GPL-3.0-or-later: siehe LICENSE (kompatibel zu Calibre, das unter GPL-3 steht).
__license__ = "GPL-3.0-or-later"


class TolinoSyncPlugin(InterfaceActionBase):
    name = "Tolino Cloud Sync"
    description = "Gleicht die Calibre-Bibliothek mit der tolino Cloud ab"
    version = PLUGIN_VERSION
    author = "moritzkeller12-beep"
    type = "InterfaceAction"
    supported_platforms = ["linux", "windows", "osx"]
    minimum_calibre_version = (6, 0, 0)
    actual_plugin = "calibre_plugins.tolino_cloud_sync.ui:TolinoSyncAction"

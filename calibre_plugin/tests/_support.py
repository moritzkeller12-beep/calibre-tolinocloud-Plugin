"""Gemeinsame Basis der Testmodule.

Enthaelt nur, was die Suite wirklich braucht: der UI-Loader mit Qt-/Calibre-
Stubs, ein echtes PyQt6-Offscreen-Fenster, ein Loopback-HTTP-Server, die
Calibre-Datenbankgrenze und das Dashboard-Doppel.
"""
import base64
import contextlib
import importlib
import json
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch


# Feste Buch- und Kontokennungen fuer die Fixtures: dieselben Werte in allen
# Testmodulen, damit eine Buchzeile ueberall denselben Schluessel hat.
UUID = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
JSON_HEADERS = {"Content-Type": "application/json"}

# Qt-/Calibre-nahe Module werden je Test mit frischen Stubs geladen; reine
# Logikmodule bleiben dieselbe Instanz.
_UI_MODULES = (
    "calibre_plugin.ui", "calibre_plugin.ui_common",
    "calibre_plugin.ui_dialog_parts", "calibre_plugin.ui_dialogs",
    "calibre_plugin.ui_problem_dialog", "calibre_plugin.ui_downloads",
    "calibre_plugin.ui_compare_model", "calibre_plugin.planning",
    "calibre_plugin.cdp_transport", "calibre_plugin.ui_workers",
    "calibre_plugin.ui_auth_workers", "calibre_plugin.ui_token_display",
    "calibre_plugin.ui_dashboard_accounts", "calibre_plugin.ui_dashboard",
    "calibre_plugin.ui_dashboard_parts", "calibre_plugin.sync_results",
)
_DIALOG_MODULES = (
    "calibre_plugin.ui_common", "calibre_plugin.ui_downloads",
    "calibre_plugin.ui_compare_model", "calibre_plugin.ui_dialog_parts",
    "calibre_plugin.ui_dialogs", "calibre_plugin.ui_problem_dialog",
)


class PreferencesCase(unittest.TestCase):

    def setUp(self):
        from .. import config

        self._original_preferences = config.PREFERENCES
        config.PREFERENCES = config.JSONConfig("test-%s" % uuid.uuid4().hex)
        self.addCleanup(setattr, config, "PREFERENCES",
                        self._original_preferences)


def refresh_jwt(iat, lifetime):
    """Kleiner JWT-artiger Refresh-Token mit ``iat`` und ``exp``."""
    payload = base64.urlsafe_b64encode(json.dumps(
        {"iat": iat, "exp": iat + lifetime}).encode()).decode().rstrip("=")
    return "h.%s.s" % payload


def exp_only_jwt(exp):
    """Kleiner JWT-artiger Refresh-Token nur mit ``exp``."""
    payload = base64.urlsafe_b64encode(json.dumps(
        {"exp": exp}).encode()).decode().rstrip("=")
    return "h.%s.s" % payload


def break_settings(case):
    from .. import config

    broken = tempfile.mkdtemp(prefix="tolino-unreadable-")
    case.addCleanup(shutil.rmtree, broken, True)
    config.PREFERENCES.file_path = broken


def record(worker, *names):
    emitted = {}
    for name in names:
        getattr(worker, name).connect(
            lambda *args, name=name: emitted.setdefault(
                name, args[0] if len(args) == 1 else args))
    return emitted


def execute_worker(worker, client, ui, success="ready"):
    emitted = record(worker, success, "failed")
    with patch.object(ui.workers.TOKEN_VAULT, "login", return_value=client):
        worker.run()
    return emitted


class FakeSignal:

    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


_WORKER_FIELDS = ("thread", "worker", "prepare_thread", "prepare_worker",
                  "snapshot_thread", "snapshot_worker", "login_thread",
                  "login_worker")


# Felder, die der Produktivcode ohne Wächter liest: das Double ist vollständig.
_DASHBOARD_FIELDS = {"account_name": "", "account_names": [],
                     "_hardware_edited": False, "_partner_chosen": False,
                     "login_button": None, "gui": None,
                     "primary": types.SimpleNamespace(
                         setDefault=lambda *_a: None, setFocus=lambda: None)}


def dashboard_stub(**attrs):
    values = dict(dict.fromkeys(_WORKER_FIELDS), **_DASHBOARD_FIELDS)
    values.update(attrs)
    return types.SimpleNamespace(**values)


def ui_module_for(test_case, qt_stub):

    class FakeIcon:
        def __init__(self, *args, **kwargs):
            self._null = not args or not getattr(args[0], "data", None)

        def isNull(self):
            return self._null

    class FakePixmap:
        def loadFromData(self, data):
            self.data = data
            return bool(data)

    qt_core = types.ModuleType("qt.core")
    qt_core.QIcon = FakeIcon
    qt_core.QPixmap = FakePixmap
    # Der echte Stub zuletzt: er ersetzt jeden Namen, den die Attrappen
    # oben nur belegen.
    for name, value in qt_stub.items():
        setattr(qt_core, name, value)
    calibre = types.ModuleType("calibre")
    calibre_gui2 = types.ModuleType("calibre.gui2")
    calibre_gui2.error_dialog = None
    calibre_gui2.info_dialog = None
    calibre_actions = types.ModuleType("calibre.gui2.actions")
    calibre_actions.InterfaceAction = object
    calibre.gui2 = calibre_gui2
    calibre_gui2.actions = calibre_actions
    # Nur die fremden Module werden zurueckgesetzt. Die UI-Module
    # bleiben nach dem Test mit ihren Stubs in sys.modules: so patcht
    # ein Test, der nach dem Aufraeumen noch eine Methode aufruft,
    # dieselbe Modulinstanz wie die getestete Klasse.
    saved = {name: sys.modules.get(name)
             for name in ("calibre", "calibre.gui2",
                          "calibre.gui2.actions", "qt.core", "qt")}
    for name, module in (("calibre", calibre),
                         ("calibre.gui2", calibre_gui2),
                         ("calibre.gui2.actions", calibre_actions),
                         ("qt", types.ModuleType("qt")),
                         ("qt.core", qt_core)):
        sys.modules[name] = module
    # Nur Module mit Qt-/Calibre-Importen werden neu geladen. Reine
    # Logikmodule (Token-Kandidaten, Crypto) bleiben dieselbe Instanz:
    # sonst patcht ein Test eine Kopie, während bereits importierter
    # Produktivcode die andere benutzt.
    for module_name in _UI_MODULES:
        sys.modules.pop(module_name, None)
    import calibre_plugin
    # Das Paket hält sonst die Referenz auf das zuvor geladene
    # ui-Modul (anderer Qt-Stub) und `from ... import ui` gäbe genau
    # diese alte Fassung zurück.
    for module_name in _UI_MODULES:
        attribute = module_name.rsplit(".", 1)[1]
        if getattr(calibre_plugin, attribute, None) is not None:
            delattr(calibre_plugin, attribute)
    ui_module = importlib.import_module("calibre_plugin.ui")
    # Tests use these modules directly; production's Calibre entrypoint does
    # not re-export them or import them eagerly.
    for name, module_name in (("common", "ui_common"),
                              ("dashboard", "ui_dashboard"),
                              ("accounts", "ui_dashboard_accounts"),
                              ("dialogs", "ui_dialogs"),
                              ("downloads", "ui_downloads"),
                              ("model", "ui_compare_model"),
                              ("workers", "ui_workers"),
                              ("sync_results", "sync_results"),
                              ("auth_workers", "ui_auth_workers")):
        setattr(ui_module, name,
                importlib.import_module("calibre_plugin." + module_name))
    # Stubs stay active until restore_stubs() so that function-level
    # imports (from calibre.gui2 import get_icons) still resolve.
    def restore_stubs():
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
    ui_module._restore_stubs_for_tests = restore_stubs
    test_case.addCleanup(ui_module._restore_stubs_for_tests)
    return ui_module


@contextlib.contextmanager
def real_thread_dialogs():
    """Dialoge mit echten PyQt6-Threads und Signalen laden, danach sauber zurückbauen."""
    try:
        from PyQt6 import QtCore, QtWidgets
    except ImportError as exc:
        raise unittest.SkipTest("PyQt6 fehlt: %s" % exc) from exc
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    qt = types.ModuleType("qt")
    qt_core = types.ModuleType("qt.core")
    for module in (QtCore, QtWidgets):
        for name in dir(module):
            if name.startswith(("Q", "Qt", "pyqt")):
                setattr(qt_core, name, getattr(module, name))
    qt.core = qt_core
    calibre = types.ModuleType("calibre")
    gui2 = types.ModuleType("calibre.gui2")
    gui2.error_dialog = gui2.info_dialog = lambda *args, **kwargs: None
    calibre.gui2 = gui2
    names = ("qt", "qt.core", "calibre", "calibre.gui2") + _DIALOG_MODULES
    saved = {name: sys.modules.get(name) for name in names}
    import calibre_plugin
    attrs = tuple(name.rsplit(".", 1)[1] for name in _DIALOG_MODULES)
    package_saved = {name: getattr(calibre_plugin, name, None) for name in attrs}
    for name in names:
        sys.modules.pop(name, None)
    sys.modules.update({"qt": qt, "qt.core": qt_core,
                        "calibre": calibre, "calibre.gui2": gui2})
    try:
        yield types.SimpleNamespace(
            app=app, QtWidgets=QtWidgets,
            dialogs=importlib.import_module("calibre_plugin.ui_dialogs"),
            downloads=importlib.import_module("calibre_plugin.ui_downloads"))
    finally:
        for name in names:
            if saved[name] is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved[name]
        for name in attrs:
            if package_saved[name] is not None:
                setattr(calibre_plugin, name, package_saved[name])
            elif hasattr(calibre_plugin, name):
                delattr(calibre_plugin, name)


class UiCase(PreferencesCase):

    def setUp(self):
        super().setUp()
        self.ui = ui_module_for(self, qt_stub=real_qt_stub())


def make_dashboard(case):
    """Echtes Dashboard mit leerem Laden und ohne Update-Netzaufruf."""
    class Dashboard(case.ui.dashboard.SyncDashboard):
        def load_values(self):
            pass

        def check_update(self):
            pass

    dashboard = Dashboard(None)
    case.addCleanup(dashboard.deleteLater)
    return dashboard


# --- Echte Qt-Oberflaeche fuer die Dialogtests -------------------------

_REAL_QT_APP = None


class _QtObject:

    def __init__(self, *args, **_kwargs):
        pass

    def moveToThread(self, thread):
        self.thread = thread

    def deleteLater(self):
        pass


class SyncThread:

    def __init__(self, parent=None, wait_result=True):
        self.started = FakeSignal()
        self.finished = FakeSignal()
        self.wait_result = wait_result
        self.wait_timeout = None
        self.stopped = False
        self.deleted = False

    def start(self):
        self.started.emit()

    def quit(self, *_args):
        self.stopped = True

    def wait(self, timeout=None):
        self.wait_timeout = timeout
        return self.wait_result

    def setParent(self, parent):
        self.parent = parent

    def isFinished(self):
        return self.wait_result

    def isRunning(self):
        return False

    def deleteLater(self):
        self.deleted = True


class SignalDescriptor:

    def __init__(self, *args, **_kwargs):
        self.name = None

    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, instance, owner=None):
        if instance is None:
            return self
        store = instance.__dict__.setdefault("_signals", {})
        return store.setdefault(self.name, FakeSignal())


class RecordingMessageBox:

    calls = []
    Yes = 1
    No = 0
    StandardButton = types.SimpleNamespace(Yes=1, No=0)

    @classmethod
    def information(cls, *args):
        cls.calls.append(("information",) + args)

    @classmethod
    def warning(cls, *args):
        cls.calls.append(("warning",) + args)

    @classmethod
    def question(cls, *args):
        cls.calls.append(("question",) + args)
        return cls.No


class RecordingMenu:

    def __init__(self, _parent=None):
        self.actions = []

    def addAction(self, label):
        self.actions.append(label)
        return label

    def exec(self, *_args):
        return None


# QIcon/QPixmap setzt ui_module_for als Doubles; alle anderen Qt-Namen
# loest der Stub direkt aus PyQt6 auf. Ein neuer Import braucht damit
# keine zweite Pflegestelle.
_QT_DOUBLES = {"QIcon", "QPixmap"}


def real_qt_stub():
    global _REAL_QT_APP
    # Der Ersatz sammelt prozessweit: jeder Dialogtest startet mit leerer Liste.
    RecordingMessageBox.calls = []
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        from PyQt6 import QtCore, QtWidgets
    except ImportError as exc:
        raise unittest.SkipTest("PyQt6 fehlt: %s" % exc) from exc
    if _REAL_QT_APP is None:
        _REAL_QT_APP = (QtWidgets.QApplication.instance()
                        or QtWidgets.QApplication([]))
    stub = {}
    for module in (QtCore, QtWidgets):
        for name in dir(module):
            if ((name.startswith("Q") or name == "Qt")
                    and name not in _QT_DOUBLES):
                stub[name] = getattr(module, name)
    stub.update({
        "QObject": _QtObject,
        "QThread": SyncThread,
        "pyqtSignal": SignalDescriptor,
        "QMessageBox": RecordingMessageBox,
        "QMenu": RecordingMenu,
        "QFileDialog": None,
    })
    return stub


# --- Wiederverwendete GUI-Test-Doubles ---------------------------------


class LocalHTTP:

    def __init__(self, responder, content_length=None):
        self.responder = responder
        self.content_length = content_length
        self.requests = []
        self._server = None
        self._thread = None

    def __enter__(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _handle(self):
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                body = self.rfile.read(length) if length else b""
                outer.requests.append({
                    "method": self.command,
                    "path": self.path,
                    "headers": {key.casefold(): value
                                for key, value in self.headers.items()},
                    "body": body,
                })
                status, headers, payload = outer.responder(
                    self.command, self.path, self.headers, body)
                payload = payload or b""
                self.send_response(status)
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(
                    outer.content_length
                    if outer.content_length is not None else len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                if outer.content_length is not None:
                    self.close_connection = True

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle

            def log_message(self, *_args):
                return None

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01},
            daemon=True)
        self._thread.start()
        return self

    @property
    def origin(self):
        host, port = self._server.server_address
        return "http://%s:%d" % (host, port)

    def url(self, path):
        return self.origin + path

    def __exit__(self, *_exc):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)
        return False


@contextlib.contextmanager
def local_tolino_endpoints(origin, partner_ids=(1, 4, 5, 8)):
    from .. import tolino as module
    from ..partners import PARTNERS

    partners = {pid: PARTNERS[pid]["token_url"] for pid in partner_ids}
    saved = module.BASE_URL
    module.BASE_URL = origin + "/bosh/rest"
    for partner_id in partner_ids:
        PARTNERS[partner_id]["token_url"] = origin + "/token/%d" % partner_id
    try:
        yield
    finally:
        module.BASE_URL = saved
        for partner_id, value in partners.items():
            PARTNERS[partner_id]["token_url"] = value


class CalibreApi:

    def __init__(self, fail=(), books=None, metadata=None, paths=None,
                 cover=None):
        self.fail = set(fail)
        self.prefs = {}
        self.pref_fail = False
        self.values = {}
        self.writes = []
        self.books = list(books or ())
        self.metadata = dict(metadata or {})
        self.paths = dict(paths or {})
        self.cover_data = cover

    def all_book_ids(self):
        return list(self.books)

    def all_field_for(self, field, book_ids):
        return {book_id: self.values.get((field, book_id), "")
                for book_id in book_ids}

    def has_id(self, book_id):
        return True

    def field_for(self, column, book_id):
        return self.values.get((column, book_id))

    def get_metadata(self, book_id):
        return dict(self.metadata.get(book_id) or {})

    def format_abspath(self, book_id, format_name):
        return self.paths.get((book_id, format_name), "")

    def cover(self, _book_id, *_args, **_kwargs):
        return self.cover_data

    def set_field(self, column, values):
        if column in self.fail:
            raise OSError("Spalte gesperrt")
        self.writes.append((column, dict(values)))
        for book_id, value in values.items():
            self.values[(column, book_id)] = value

    def pref(self, name, default=None):
        return self.prefs.get(name, default)

    def set_pref(self, name, value):
        if self.pref_fail:
            raise OSError("Bibliothek gesperrt")
        self.prefs[name] = value


class CalibreDatabase:

    def __init__(self, columns=None, fail=(), create_error=None, dbpath="",
                 books=None, metadata=None, paths=None, cover=None):
        self.field_metadata = dict(columns or {})
        self.dbpath = dbpath
        self.api = CalibreApi(fail, books, metadata, paths, cover)
        self.created = []
        self.specs = []
        self.create_error = create_error

    @property
    def new_api(self):
        return self.api

    def create_custom_column(self, label, name, datatype, *_args, **_kwargs):
        if self.create_error is not None:
            raise self.create_error
        self.created.append(label)
        self.specs.append((label, datatype))
        return len(self.created)

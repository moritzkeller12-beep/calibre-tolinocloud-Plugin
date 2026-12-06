"""Lebenszyklus des Anmeldefensters ohne echten Browser.

Prozess, DevTools-Port und Profilordner sind Doubles bzw. echte temporaere
Verzeichnisse; die Zustandsuebergaenge (starten, warten, besitzen,
schliessen) laufen im Produktivcode.
"""
import itertools
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from .. import cdp
from ..errors import TolinoAuthError

PID = 4194304  # liegt ueber pid_max: keine echte Prozessgruppe
REAL_MKDTEMP = tempfile.mkdtemp
# Prozessgruppen (killpg) gibt es nur unter POSIX.
POSIX_ONLY = unittest.skipUnless(os.name == "posix",
                                 "Prozessgruppen gibt es nur unter POSIX")


class FakeProcess:

    def __init__(self, alive=True, exits_on=("terminate", "kill"), pid=PID):
        self.pid = pid
        self.alive = alive
        self.exits_on = exits_on
        self.actions = []

    def poll(self):
        return None if self.alive else 0

    def terminate(self):
        self.actions.append("terminate")
        if "terminate" in self.exits_on:
            self.alive = False

    def kill(self):
        self.actions.append("kill")
        if "kill" in self.exits_on:
            self.alive = False

    def wait(self, timeout=None):
        self.actions.append("wait")
        if self.alive:
            raise subprocess.TimeoutExpired("chromium", timeout)
        return 0


class LaunchCase(unittest.TestCase):

    def setUp(self):
        self._saved = dict(cdp._LAUNCHED)
        cdp._LAUNCHED.update({"process": None, "port": None,
                              "profile": ""})
        self.created = []
        self.addCleanup(self._restore)

    def _restore(self):
        for path in self.created:
            shutil.rmtree(path, ignore_errors=True)
        cdp._LAUNCHED.clear()
        cdp._LAUNCHED.update(self._saved)

    def mkdtemp(self, **_kwargs):
        path = REAL_MKDTEMP(prefix="cdp-test-")
        self.created.append(path)
        return path

    def isolate(self, browsers, **popen_kwargs):
        return (
            patch("calibre_plugin.cdp.browser_finder.find_browsers",
                  return_value=(browsers, "ok")),
            patch("calibre_plugin.cdp.subprocess.Popen", **popen_kwargs),
            patch("calibre_plugin.cdp.tempfile.mkdtemp",
                  side_effect=self.mkdtemp),
        )


class StartTests(LaunchCase):


    def test_a_stuck_process_does_not_start_a_second_browser(self):
        stuck = FakeProcess(exits_on=())
        patches = self.isolate([["/haengt"], ["/usr/bin/chromium"]],
                               return_value=stuck)
        with patches[0], patches[1] as popen, patches[2], \
                patch("calibre_plugin.cdp._http_get_json", return_value=None), \
                patch("calibre_plugin.cdp.time.monotonic",
                      side_effect=itertools.count(0, 100).__next__):
            with self.assertRaises(TolinoAuthError) as caught:
                cdp.launch_reader_window()
        self.assertEqual(1, popen.call_count)
        self.assertIn("nicht beenden", str(caught.exception))
        # Der laufende Prozess bleibt als eigener Besitzer vermerkt und sein
        # Profil bleibt, solange er es benutzt.
        self.assertIs(stuck, cdp._LAUNCHED["process"])
        self.assertTrue(os.path.isdir(cdp._LAUNCHED["profile"]))


class OwnershipTests(LaunchCase):


    @POSIX_ONLY
    def test_a_still_answering_endpoint_keeps_profile_and_owner(self):
        profile = self.mkdtemp()
        process = FakeProcess()
        cdp._LAUNCHED.update({"process": process, "port": 5555,
                              "profile": profile})
        version = {"webSocketDebuggerUrl":
                   "ws://127.0.0.1:5555/devtools/browser/x"}
        with patch("calibre_plugin.cdp._http_get_json", return_value=version), \
                patch("calibre_plugin.cdp.os.killpg",
                      side_effect=lambda *_a: setattr(process, "alive", False)):
            self.assertFalse(cdp.close_grabber_window(timeout=0.3))
        self.assertTrue(os.path.isdir(profile))
        self.assertIs(process, cdp._LAUNCHED["process"])


class FakeWs:

    def __init__(self, messages=()):
        self.messages = list(messages)
        self.sent = []
        self.closed = False

    def send_json(self, obj):
        self.sent.append(obj)

    def recv_json(self, timeout=10):
        return self.messages.pop(0) if self.messages else {"id": -1}

    def close(self):
        self.closed = True


def value_message(message_id, value):
    return {"id": message_id, "result": {"result": {"value": value}}}


class IdbTokenTests(unittest.TestCase):

    def test_databases_are_merged_and_duplicates_removed(self):
        ws = FakeWs([
            value_message(1, json.dumps({"refresh": ["r1", "r2"],
                                         "hardware": ["h1"]})),
            {"id": 2, "error": {"message": "DB kaputt"}},
            value_message(3, json.dumps({"refresh": ["r2"],
                                         "hardware": ["h1", "h2"]})),
        ])
        with patch("calibre_plugin.cdp._open_target", return_value=ws):
            merged = cdp.read_idb_tokens((5555, "/devtools/page/x"),
                                         ["db1", "db2", "db3"])
        self.assertEqual({"refresh": ["r1", "r2"],
                          "hardware": ["h1", "h2"]}, merged)
        self.assertTrue(ws.closed)
        self.assertEqual(3, len(ws.sent))

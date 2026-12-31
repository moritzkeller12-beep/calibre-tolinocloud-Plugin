"""Anmeldung, Token-Rotation und Schreibpfade -- über echte Sockets.

Der Client spricht einen Loopback-HTTP-Server an, statt `urlopen` zu
ersetzen: geprüft wird, was tatsächlich über die Leitung geht (Formular,
Kopfdaten, Rotationsreihenfolge, Multipart-Body, PATCH-Nutzlast). Das sind
die Fehler, die den Nutzer ausloggen, einen Einmal-Token verbrennen oder
falsche Daten in die Cloud schreiben.
"""
import base64
import contextlib
import json
import time
from http.client import IncompleteRead
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from ..errors import TolinoApiError, TolinoAuthError, TolinoError
from ..sync_data import READ_TAG
from ..tolino import TolinoClient
from ._support import (JSON_HEADERS, LocalHTTP, local_tolino_endpoints)

HARDWARE = "11111111-1111-4111-8111-111111111111"
TOKEN_BODY = json.dumps({"access_token": "acc-1", "refresh_token": "rot-1",
                         "expires_in": 3600}).encode()


def token_server(body=TOKEN_BODY, status=200, extra=None):

    def responder(method, path, headers, payload):
        if path.startswith("/token/"):
            if extra is not None:
                return extra(method, path, headers, payload)
            return status, {"Content-Type": "application/json"}, body
        return 404, {}, b""

    return LocalHTTP(responder)


@contextlib.contextmanager
def served(http, refresh="start", hardware=HARDWARE, **options):
    with http as server, local_tolino_endpoints(server.origin):
        yield TolinoClient(1, hardware, refresh=refresh, **options), server


class RedirectSafetyTests(unittest.TestCase):

    def test_a_broken_redirect_url_is_rejected_as_unsafe(self):
        """Ein kaputter Link ist N02, kein roher ValueError (E99)."""
        from urllib.request import Request

        from ..tolino import _SafeRedirects

        request = Request("https://bosh.pageplace.de/bosh/rest/x")
        for target in ("https://[::1", "https://example.com:bad/"):
            with self.subTest(target=target):
                with self.assertRaises(TolinoApiError) as caught:
                    _SafeRedirects().redirect_request(
                        request, None, 302, "Found", {}, target)
                self.assertEqual("N02", caught.exception.code)


class LoginTests(unittest.TestCase):

    def test_login_exchanges_the_token_and_reports_the_rotation(self):
        saved = []
        with served(token_server(),
                    token_callback=lambda token, _previous:
                    saved.append(token)) as (client, server):
            self.assertEqual("rot-1", client.login())
            self.assertEqual("rot-1", client.login())
            self.assertEqual(1, len(server.requests))
            request = server.requests[0]
        self.assertEqual(["rot-1"], saved)
        self.assertIn("grant_type=refresh_token", request["body"].decode())
        self.assertIn("refresh_token=start", request["body"].decode())

    def test_the_refresh_request_omits_scope_like_the_firmware(self):
        payload = base64.urlsafe_b64encode(json.dumps(
            {"scope": "bosh shop", "iat": 1, "exp": 1000000}).encode()
        ).decode().rstrip("=")
        refresh = "h.%s.s" % payload
        with served(token_server(), refresh=refresh) as (client, server):
            self.assertEqual("rot-1", client.login())
            form = parse_qs(server.requests[0]["body"].decode())
        self.assertEqual(["client_id", "grant_type", "refresh_token"],
                         sorted(form))
        self.assertEqual([refresh], form["refresh_token"])


def json_reply(payload):
    return 200, JSON_HEADERS, json.dumps(payload).encode()


DEVICES_BODY = json.dumps({"deviceListResponse": {"devices": [
    {"deviceId": HARDWARE, "deviceLastUsage": "2026-01-01"}]}}).encode()


def devices_reply(_method, _path, _headers, _payload):
    return 200, JSON_HEADERS, DEVICES_BODY


class RetryTests(unittest.TestCase):


    def test_a_failing_token_callback_stops_the_login(self):
        def fail(_token, _previous):
            raise OSError("Platte voll")

        spent = []
        for callback in (fail, lambda _token, _previous: False):
            with self.subTest(callback=callback):
                with served(
                        token_server(), token_callback=callback,
                        token_rejected_callback=spent.append) as (
                            client, server):
                    with self.assertRaises(TolinoError) as caught:
                        client.login()
                self.assertNotIsInstance(caught.exception, TolinoAuthError)
                self.assertIn("gespeichert", str(caught.exception))
                self.assertIsNone(client.access)
                self.assertEqual("rot-1", client.refresh)
                self.assertEqual([], spent)

    def test_a_failed_update_retry_does_not_confirm_hardware_on_inventory(self):
        saved = []
        update_ids = []

        def responder(method, path, headers, payload):
            if path.startswith("/token/"):
                return 200, JSON_HEADERS, TOKEN_BODY
            if path.endswith("/devices/list"):
                return devices_reply(method, path, headers, payload)
            if "/inventory/delta" in path:
                return 200, JSON_HEADERS, b'{"PublicationInventory": {"edata": []}}'
            if method == "GET":
                return 200, JSON_HEADERS, b'{"metadata": {}}'
            update_ids.append(headers["hardware_id"])
            return 400, {}, b"{}"

        with served(LocalHTTP(responder), hardware="old-hardware",
                    hardware_callback=saved.append) as (client, server):
            with self.assertRaises(TolinoError):
                client.update_metadata("book", {"title": "Neu"})
            self.assertEqual([], client.inventory())
        self.assertEqual(["old-hardware", HARDWARE], update_ids)
        self.assertEqual([], saved)
        self.assertFalse(client._hw_adopted)


class Backend:

    def __init__(self):
        self.metadata = {}
        self.revision = 7
        self.patches = []
        self.patch_bodies = []
        self.upload_reply = {"metadata": {"deliverableId": "neu-1"}}
        self.download_info = {"DownloadInfo": {
            "contentUrl": "https://example.invalid/buch.epub"}}
        self.inventory = {"PublicationInventory": {"edata": []}}
        self.sync_response = None
        self.ignore_put = False
        self.hide_metadata = False
        self.deleted = []
        self.cover_posts = []
        self.server = LocalHTTP(self.respond)

    def respond(self, method, path, headers, payload):
        if path.startswith("/bosh/rest/upload"):
            return json_reply(self.upload_reply)
        if path.startswith("/bosh/rest/meta/"):
            query = parse_qs(urlsplit(path).query)
            deliverable = query.get("deliverableId", [""])[0]
            if method == "PUT":
                if not self.ignore_put:
                    sent = json.loads(payload or b"{}")
                    self.metadata.setdefault(deliverable, {}).update(
                        sent.get("uploadMetaData") or {})
                return json_reply({})
            if self.hide_metadata:
                return json_reply({})
            return json_reply({
                "metadata": dict(self.metadata.get(deliverable, {}))})
        if path.startswith("/bosh/rest/inventory/delta"):
            return json_reply(self.inventory)
        if path.startswith("/bosh/rest/sync-data"):
            body = json.loads(payload or b"{}")
            self.patch_bodies.append(body)
            if self.sync_response is not None:
                return json_reply(self.sync_response)
            if body.get("patches"):
                self.revision += 1
            return json_reply({"revision": self.revision,
                               "patches": self.patches})
        if path.startswith("/bosh/rest/cover"):
            self.cover_posts.append({"headers": headers, "body": payload})
            return json_reply({})
        if path.startswith("/bosh/rest/deletecontent"):
            self.deleted.append(path)
            return json_reply({})
        if path.startswith("/bosh/rest/cloud/downloadinfo"):
            return json_reply(self.download_info)
        return 404, {}, b""


@contextlib.contextmanager
def write_client(backend):
    with backend.server as server, local_tolino_endpoints(server.origin):
        client = TolinoClient(1, HARDWARE, refresh="start")
        client.access, client.expires_at = "acc-1", time.time() + 3600
        yield client


def sent_body(backend, index):
    return json.loads(backend.server.requests[index]["body"] or b"{}")


def read_tag_path(book_id, tag_id=None):
    path = "/publications/%s/tags" % book_id
    return "%s/%s" % (path, tag_id) if tag_id else path


class UploadTests(unittest.TestCase):

    def test_the_file_is_sent_as_multipart_and_its_new_id_returned(self):
        backend = Backend()
        with write_client(backend) as client, self.temporary_epub() as path:
            self.assertEqual("neu-1", client.upload(path))
        request = backend.server.requests[0]
        self.assertEqual("POST", request["method"])
        self.assertTrue(request["path"].endswith("/upload"))
        self.assertIn("multipart/form-data; boundary=",
                      request["headers"]["content-type"])
        self.assertIn(b'filename="Buch.epub"', request["body"])
        self.assertIn(b"EPUB-DATEN", request["body"])
        self.assertIn(b"application/epub+zip", request["body"])
        self.assertEqual("acc-1", request["headers"]["t_auth_token"])


    def temporary_epub(self):
        import tempfile, pathlib
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = pathlib.Path(directory.name, "Buch.epub")
        path.write_bytes(b"EPUB-DATEN")
        return contextlib.nullcontext(str(path))


class MetadataTests(unittest.TestCase):

    def test_fields_are_merged_and_read_back(self):
        backend = Backend()
        backend.metadata["d1"] = {"title": "Alt", "author": "A", "isbn": ""}
        with write_client(backend) as client:
            result = client.update_metadata(
                "d1", {"title": "Neu", "isbn": "9780306406157"})
        self.assertEqual({"title": "Neu", "author": "A",
                          "isbn": "9780306406157"}, result)
        self.assertEqual(["GET", "PUT", "GET"],
                         [r["method"] for r in backend.server.requests])
        self.assertEqual({"title": "Neu", "author": "A",
                          "isbn": "9780306406157"},
                         sent_body(backend, 1)["uploadMetaData"])


class FakeResponse:

    def __init__(self, data):
        self.data = data

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def download_backend(content_url):
    backend = Backend()
    backend.download_info = {"DownloadInfo": {"contentUrl": content_url}}
    return backend


class DownloadContentTests(unittest.TestCase):


    def test_a_truncated_content_response_is_a_network_error(self):
        backend = download_backend("https://cdn.pageplace.de/buch.epub")

        class TruncatedResponse(FakeResponse):
            def read(self):
                raise IncompleteRead(b"PK", 100)

        opener = types.SimpleNamespace(
            open=lambda *_args, **_kwargs: TruncatedResponse(b""))
        with write_client(backend) as client, patch(
                "calibre_plugin.tolino._DOWNLOAD_OPENER", opener):
            with self.assertRaises(TolinoApiError) as caught:
                client.download("d1")
        self.assertEqual("N01", caught.exception.code)
        self.assertIn("Verbindung", caught.exception.short)


class ReadMarkTests(unittest.TestCase):


    def test_unreading_removes_every_read_mark_and_keeps_other_tags(self):
        backend = Backend()
        backend.patches = [
            {"op": "add", "path": read_tag_path("d1", "tag-9"),
             "value": {"name": READ_TAG, "category": "system",
                       "revision": 3}},
            {"op": "add", "path": read_tag_path("d1", "tag-2"),
             "value": {"name": READ_TAG, "category": "collection",
                       "revision": 4}},
            {"op": "add", "path": "/publications/d2/tags/tag-8",
             "value": {"name": "Grenzwelten", "category": "collection"}},
        ]
        with write_client(backend) as client:
            client.mark_read_many(["d1", "d2"], finished=False)
        body = backend.patch_bodies[-1]
        self.assertEqual(
            [("remove", "system", "tag-9", 3),
             ("remove", "collection", "tag-2", 4)],
            [(entry["op"], entry["value"]["category"],
              entry["path"].rsplit("/", 1)[-1], entry["value"]["revision"])
             for entry in body["patches"]])


class InventoryTests(unittest.TestCase):

    def test_a_complete_inventory_is_returned(self):
        backend = Backend()
        backend.inventory = {"PublicationInventory": {"edata": [
            {"deliverableId": "d1", "title": "Gut", "authors": "Autor"}]}}
        with write_client(backend) as client:
            self.assertEqual(["d1"],
                             [row["tolino_id"] for row in client.inventory()])


class DeleteAndDownloadTests(unittest.TestCase):

    def test_delete_names_the_deliverable(self):
        backend = Backend()
        with write_client(backend) as client:
            client.delete("d 1/ä")
        self.assertEqual(1, len(backend.deleted))
        self.assertIn("deliverableId=d%201/%C3%A4", backend.deleted[0])

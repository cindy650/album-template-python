"""Exercise multipart upload contracts without contacting MySQL or OSS."""

import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pymysql


def load_routes():
    spec = importlib.util.spec_from_file_location(
        "font_upload_routes_under_test",
        Path(__file__).resolve().parents[1] / "backend/api/routes/catalog.py",
    )
    module = importlib.util.module_from_spec(spec)
    context = SimpleNamespace(catalog_repository=Mock(), file_storage_service=Mock())
    with patch.dict(sys.modules, {
        "backend.context": context,
        spec.name: module,
    }):
        spec.loader.exec_module(module)
    return module


routes = load_routes()


class FontBatchUploadTests(unittest.TestCase):
    def setUp(self):
        self.uploads = []

        def upload_file(path, key):
            self.uploads.append((path, key, path.read_bytes()))
            return {"ok": True, "url": f"https://fonts.example/{key}"}

        self.storage = SimpleNamespace(upload_file=Mock(side_effect=upload_file))
        self.repository = SimpleNamespace(
            create_font=Mock(side_effect=lambda payload: {"id": 1, **payload})
        )
        self.patches = patch.multiple(
            routes, file_storage_service=self.storage,
            catalog_repository=self.repository,
        )
        self.patches.start()
        self.addCleanup(self.patches.stop)
        app = FastAPI()
        app.include_router(routes.router, prefix="/api/v1")
        self.client = self.enterContext(TestClient(app))

    def post(self, files, data=None):
        return self.client.post("/api/v1/fonts/upload", files=files, data=data)

    def test_multiple_files_use_their_own_full_names(self):
        response = self.post([
            ("files", ("First.TTF", b"first", "font/ttf")),
            ("files", ("Second.otf", b"second", "font/otf")),
        ], {"font_name": "ignored shared name", "font_family": "ignored", "enabled": "false"})
        self.assertEqual(response.status_code, 201)
        result = response.json()["data"]
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["success_count"], 2)
        self.assertEqual(result["errors"], [])
        self.assertEqual([item["font_name"] for item in result["items"]], ["First.TTF", "Second.otf"])
        for item in result["items"]:
            self.assertEqual(item["font_family"], item["font_name"])
            self.assertFalse(item["enabled"])
            self.assertTrue(item["file_path"].startswith("https://fonts.example/font_repository/"))
        self.assertEqual([item[2] for item in self.uploads], [b"first", b"second"])
        self.assertTrue(all(not path.exists() for path, _, _ in self.uploads))

    def test_single_files_field_still_returns_batch_envelope(self):
        response = self.post([("files", ("One.woff2", b"font"))])
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["data"]["success_count"], 1)

    def test_legacy_file_accepts_custom_name_and_returns_one_record(self):
        response = self.post([("file", ("One.ttf", b"font"))], {
            "font_name": "Custom name", "font_family": "Family", "post_script_name": "PSName",
        })
        self.assertEqual(response.status_code, 201)
        item = response.json()["data"]
        self.assertEqual(item["font_name"], "Custom name")
        self.assertEqual(item["font_family"], "Family")
        self.assertEqual(item["post_script_name"], "PSName")
        self.assertNotIn("items", item)

    def test_bad_files_do_not_prevent_later_successes(self):
        with patch.object(routes, "MAX_FONT_BYTES", 5):
            response = self.post([
                ("files", ("Bad.txt", b"text")),
                ("files", ("Empty.ttf", b"")),
                ("files", ("Large.ttf", b"123456")),
                ("files", ("Good.otf", b"font")),
            ])
        self.assertEqual(response.status_code, 200)
        result = response.json()["data"]
        self.assertEqual((result["success_count"], result["failed_count"]), (1, 3))
        self.assertEqual([error["index"] for error in result["errors"]], [0, 1, 2])
        self.assertEqual([error["status_code"] for error in result["errors"]], [400, 400, 413])
        self.assertEqual(result["items"][0]["font_name"], "Good.otf")
        self.repository.create_font.assert_called_once()

    def test_oss_failure_does_not_write_record_and_later_files_continue(self):
        self.storage.upload_file.side_effect = [
            {"ok": False, "error": "OSS unavailable"},
            {"ok": True, "url": "https://fonts.example/good.otf"},
        ]
        response = self.post([
            ("files", ("Failed.ttf", b"font")),
            ("files", ("Good.otf", b"font")),
        ])
        result = response.json()["data"]
        self.assertEqual((result["success_count"], result["failed_count"]), (1, 1))
        self.assertEqual(result["errors"][0]["status_code"], 502)
        self.repository.create_font.assert_called_once()

    def test_duplicate_database_name_cannot_overwrite_existing_oss_object(self):
        self.repository.create_font.side_effect = [
            pymysql.IntegrityError(1062, "Duplicate font_name"),
            {"id": 2, "font_name": "Same.ttf"},
        ]
        response = self.post([
            ("files", ("Same.ttf", b"first")),
            ("files", ("Same.ttf", b"second")),
        ])
        result = response.json()["data"]
        self.assertEqual((result["success_count"], result["failed_count"]), (1, 1))
        self.assertEqual(result["errors"][0]["status_code"], 409)
        keys = [key for _, key, _ in self.uploads]
        self.assertNotEqual(keys[0], keys[1])
        self.assertTrue(all(key.endswith("/Same.ttf") for key in keys))

    def test_all_failed_batch_and_missing_input(self):
        response = self.post([("files", ("Bad.txt", b"text"))])
        self.assertEqual(response.status_code, 200)
        result = response.json()["data"]
        self.assertEqual((result["success_count"], result["failed_count"]), (0, 1))
        self.assertEqual(self.client.post("/api/v1/fonts/upload").status_code, 400)
        self.storage.upload_file.assert_not_called()

    def test_rejects_ambiguous_or_oversized_batches_before_uploading(self):
        response = self.post([
            ("file", ("Legacy.ttf", b"font")),
            ("files", ("Batch.ttf", b"font")),
        ])
        self.assertEqual(response.status_code, 400)
        with patch.object(routes, "MAX_FONT_BATCH_FILES", 1):
            response = self.post([
                ("files", ("First.ttf", b"font")),
                ("files", ("Second.ttf", b"font")),
            ])
        self.assertEqual(response.status_code, 400)
        self.storage.upload_file.assert_not_called()


if __name__ == "__main__":
    unittest.main()

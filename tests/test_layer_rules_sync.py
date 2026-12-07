"""Rules-only sync: preserve independent artwork, reject ambiguous identities."""

from contextlib import contextmanager
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import sys
from threading import Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.catalog.layer_rules import apply_layer_rules, collect_layer_rules
from backend.catalog.repository import CatalogRepository


def text(layer_id, rules="", **fields):
    return {"id": layer_id, "type": "IText", "rules": rules, **fields}


class LayerRulesTests(unittest.TestCase):
    def test_nested_different_order_changes_only_rules_without_mutating_inputs(self):
        source = {"objects": [text("name", "new rule", text="source", left=1)]}
        target = {"objects": [
            {"id": "workarea", "width": 999, "rules": "untouched"},
            {"id": "group", "type": "Group", "objects": [
                text("other", "own"),
                text("name", "old", text="target", left=190, width=48,
                     fontFamily="BellMT", fontUrl="https://example/font.ttf", styles={"0": {}}),
            ]},
        ], "animations": [1], "dataSources": [{"id": "name"}]}
        before = deepcopy(target)
        rules, skipped = collect_layer_rules(source)
        result, report = apply_layer_rules(target, rules)
        expected = deepcopy(target)
        expected["objects"][1]["objects"][1]["rules"] = "new rule"
        self.assertEqual(result, expected)
        self.assertEqual(target, before)
        self.assertEqual(source["objects"][0]["rules"], "new rule")
        self.assertEqual(skipped, [])
        self.assertEqual(report["updated_count"], 1)

    def test_blank_missing_and_duplicate_sources_are_skipped(self):
        source = {"objects": [text("blank", " \n "), text("dup", "a"),
            {"type": "Group", "objects": [text("dup", "b")]},
            {"id": "no-type", "rules": "x"}]}
        rules, skipped = collect_layer_rules(source, [
            {"id": "blank", "rules": "  "}, {"id": "dup", "rules": "new"},
            {"id": "missing", "rules": "new"}, {"id": "no-type", "rules": "x"},
            {"id": "workarea", "rules": "x"},
        ])
        self.assertEqual(rules, [])
        self.assertEqual([s["reason"] for s in skipped], [
            "empty_rules", "source_duplicate_id", "source_layer_not_found",
            "source_type_missing", "source_layer_not_found",
        ])

    def test_missing_duplicate_and_different_type_targets_unchanged(self):
        source = {"objects": [text("missing", "x"), text("dup", "x"), text("wrong", "x")]}
        target = {"objects": [text("dup", "a"), {"objects": [text("dup", "b")]},
            {"id": "wrong", "type": "Image", "src": "https://example/image.png"}]}
        rules, _ = collect_layer_rules(source)
        result, report = apply_layer_rules(target, rules)
        self.assertEqual(result, target)
        self.assertEqual(report["updated_count"], 0)
        self.assertEqual([s["reason"] for s in report["skipped"]], [
            "target_layer_not_found", "target_duplicate_id", "type_mismatch",
        ])

    def test_matching_same_rule_is_idempotent(self):
        doc = {"objects": [text("name", "  exact whitespace preserved  ")]}
        rules, _ = collect_layer_rules(doc)
        _, report = apply_layer_rules(doc, rules)
        self.assertEqual((report["synced_count"], report["updated_count"], report["unchanged_count"]), (1, 0, 1))


class MemoryConnection:
    """Transactional SQL boundary fixture; never opens any database."""
    def __init__(self):
        self.rows = [
            {"id": 11, "size_option_id": "9*6", "layers_json": json.dumps({"objects": [text("name", "", text="source", left=1)]})},
            {"id": 12, "size_option_id": "10*8", "layers_json": json.dumps({"objects": [text("name", "old", text="target", left=222)]})},
            {"id": 13, "size_option_id": "12*12", "layers_json": "{}"},
        ]
        self.writes = []
        self.fail_on_update = False

    def execute(self, sql, params=()):
        if sql.startswith("SELECT id FROM size_templates"):
            return SimpleNamespace(fetchone=lambda: {"id": 75} if params == (75,) else None)
        if sql.startswith("SELECT id, size_option_id, layers_json"):
            assert params == (75,) and "FOR UPDATE" in sql
            return SimpleNamespace(fetchall=lambda: deepcopy(self.rows))
        if sql.startswith("UPDATE size_template_options"):
            if self.fail_on_update and self.writes:
                raise RuntimeError("write interrupted")
            assert params[3] == 75
            next(row for row in self.rows if row["id"] == params[2])["layers_json"] = params[0]
        elif not sql.startswith("UPDATE size_templates SET updated_at"):
            raise AssertionError(f"Unexpected SQL: {sql}")
        self.writes.append((sql, params))

    @contextmanager
    def transaction(self):
        before = deepcopy(self.rows)
        try:
            yield self
        except Exception:
            self.rows = before
            raise


def load_routes(repository):
    spec = importlib.util.spec_from_file_location(
        "layer_rule_routes_under_test", Path(__file__).resolve().parents[1] / "backend/api/routes/catalog.py",
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "backend.context": SimpleNamespace(catalog_repository=repository, file_storage_service=Mock()),
        spec.name: module,
    }):
        spec.loader.exec_module(module)
    return module


class LayerRulesEndpointTests(unittest.TestCase):
    def setUp(self):
        self.connection = MemoryConnection()
        self.repository = CatalogRepository.__new__(CatalogRepository)
        self.repository._lock = Lock()
        self.repository.connect = self.connection.transaction
        routes = load_routes(self.repository)
        app = FastAPI()
        app.include_router(routes.router, prefix="/api/v1")
        self.client = self.enterContext(TestClient(app))
        self.payload = {
            "source_size_option_id": "9*6", "target_size_option_ids": ["10*8", "12*12"],
            "layer_rules": [{"id": "name", "rules": "freshly entered"}],
        }

    def post(self, payload=None, template_id=75):
        return self.client.post(f"/api/v1/size-templates/{template_id}/sync-layer-rules", json=payload or self.payload)

    def test_http_saves_only_source_and_matching_target_rules(self):
        before = deepcopy(self.connection.rows)
        response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()["data"]
        self.assertEqual((data["source_saved_count"], data["synced_count"], data["updated_count"], data["skipped_count"]), (1, 1, 1, 1))
        self.assertEqual(data["results"][1]["skipped"], [{"layer_id": "name", "reason": "target_layer_not_found"}])
        for index in (0, 1):
            expected = json.loads(before[index]["layers_json"])
            expected["objects"][0]["rules"] = "freshly entered"
            self.assertEqual(json.loads(self.connection.rows[index]["layers_json"]), expected)
        self.assertEqual(self.connection.rows[2], before[2])
        self.connection.writes.clear()
        repeated = self.post().json()["data"]
        self.assertEqual(repeated["updated_count"], 0)
        self.assertEqual(self.connection.writes, [])

    def test_saved_source_rules_work_without_inline_rules(self):
        doc = json.loads(self.connection.rows[0]["layers_json"])
        doc["objects"][0]["rules"] = "saved"
        self.connection.rows[0]["layers_json"] = json.dumps(doc)
        payload = {k: v for k, v in self.payload.items() if k != "layer_rules"}
        data = self.post(payload).json()["data"]
        self.assertEqual((data["synced_count"], data["source_saved_count"]), (1, 0))

    def test_missing_template_or_cross_template_option_never_writes(self):
        self.assertEqual(self.post(template_id=999).status_code, 404)
        for key, value in [("source_size_option_id", "foreign-option"), ("target_size_option_ids", ["10*8", "foreign-option"])]:
            self.assertEqual(self.post({**self.payload, key: value}).status_code, 404)
        self.assertEqual(self.connection.writes, [])

    def test_empty_rules_never_clear_existing_target_rules(self):
        before = deepcopy(self.connection.rows)
        data = self.post({**self.payload, "layer_rules": [{"id": "name", "rules": " \n "}]}).json()["data"]
        self.assertEqual(data["source_skipped"], [{"layer_id": "name", "reason": "empty_rules"}])
        self.assertEqual(self.connection.rows, before)
        self.assertEqual(self.connection.writes, [])

    def test_unknown_source_layer_is_reported_without_saving_other_fields(self):
        data = self.post({**self.payload, "layer_rules": [{"id": "unsaved", "rules": "new"}]}).json()["data"]
        self.assertEqual(data["source_skipped"][0]["reason"], "source_layer_not_found")
        self.assertEqual(self.connection.writes, [])

    def test_all_submitted_rules_include_nested_layers_without_changing_artwork(self):
        for row in self.connection.rows[:2]:
            doc = json.loads(row["layers_json"])
            doc["objects"].append({"id": "group", "type": "Group", "objects": [
                text("date", "old date", text="own text", left=row["id"]),
            ]})
            row["layers_json"] = json.dumps(doc)
        before = deepcopy(self.connection.rows)
        payload = {**self.payload, "target_size_option_ids": ["10*8"], "layer_rules": [
            {"id": "name", "rules": "new name"}, {"id": "date", "rules": "new date"},
        ]}
        data = self.post(payload).json()["data"]
        self.assertEqual((data["synced_count"], data["source_saved_count"]), (2, 2))
        for index in (0, 1):
            expected = json.loads(before[index]["layers_json"])
            expected["objects"][0]["rules"] = "new name"
            expected["objects"][1]["objects"][0]["rules"] = "new date"
            self.assertEqual(json.loads(self.connection.rows[index]["layers_json"]), expected)

    def test_repeated_submitted_id_is_skipped_not_guessed(self):
        data = self.post({**self.payload, "layer_rules": [
            {"id": "name", "rules": "first"}, {"id": "name", "rules": "second"},
        ]}).json()["data"]
        self.assertEqual(data["source_skipped"], [{"layer_id": "name", "reason": "source_duplicate_id"}])
        self.assertEqual(self.connection.writes, [])

    def test_invalid_selection_and_extra_artwork_fields_rejected(self):
        bad_payloads = [
            {**self.payload, "target_size_option_ids": []},
            {**self.payload, "target_size_option_ids": ["9*6"]},
            {**self.payload, "target_size_option_ids": ["10*8", "10*8"]},
            {**self.payload, "target_size_option_ids": [" "]},
            {**self.payload, "layer_rules": [{"id": "name", "rules": "x", "text": "forbidden"}]},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                self.assertEqual(self.post(payload).status_code, 422)
        self.assertEqual(self.connection.writes, [])

    def test_corrupt_target_aborts_before_any_source_write(self):
        self.connection.rows[2]["layers_json"] = "not json"
        before = deepcopy(self.connection.rows)
        self.assertEqual(self.post().status_code, 400)
        self.assertEqual(self.connection.rows, before)
        self.assertEqual(self.connection.writes, [])

    def test_interrupted_write_rolls_back_source_and_targets(self):
        self.connection.fail_on_update = True
        before = deepcopy(self.connection.rows)
        with self.assertRaisesRegex(RuntimeError, "write interrupted"):
            self.repository.sync_size_template_layer_rules(75, self.payload)
        self.assertEqual(self.connection.rows, before)


if __name__ == "__main__":
    unittest.main()

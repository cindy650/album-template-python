import json
import tempfile
import unittest
from contextlib import contextmanager
from copy import deepcopy
from threading import Lock
from unittest.mock import patch

from backend.orders.repository import OrderRepository
from backend.templates.image_generator import TemplateImageGenerator


class _Cursor:
    def __init__(self, row=None):
        self.row = row

    def fetchone(self):
        return self.row


class _Connection:
    def __init__(self, template=None, layers=None, template_id=78):
        self.row = {
            "size_template_id": template_id,
            "matched_template_json": json.dumps(template or {}),
            "resolved_layers_json": json.dumps(layers or {}),
        }
        self.commits = 0

    def execute(self, sql, params=()):
        if sql.lstrip().upper().startswith("SELECT"):
            return _Cursor(dict(self.row))
        if sql.lstrip().upper().startswith("UPDATE"):
            self.row["matched_template_json"] = params[0]
            self.row["resolved_layers_json"] = params[1]
            return _Cursor()
        raise AssertionError(sql)

    def commit(self):
        self.commits += 1


class InitialTemplateSnapshotTests(unittest.TestCase):
    def make_repository(self, connection):
        repository = OrderRepository.__new__(OrderRepository)
        repository._lock = Lock()

        @contextmanager
        def connect():
            yield connection

        repository.connect = connect
        return repository

    def test_initial_snapshot_never_overwrites_manual_or_existing_layers(self):
        for template, layers, template_id in (
            ({"manual_selection": True}, {}, 78),
            ({}, {"objects": [{"text": "人工修改"}]}, 78),
            ({}, {}, 79),
        ):
            with self.subTest(template=template, layers=layers, template_id=template_id):
                connection = _Connection(template, layers, template_id)
                before = deepcopy(connection.row)
                result = self.make_repository(connection).save_initial_template_resolution(
                    1088, {"template_id": 78}, {"objects": [{"text": "示例"}]}
                )
                self.assertFalse(result)
                self.assertEqual(connection.row, before)
                self.assertEqual(connection.commits, 0)

    def test_later_automation_does_not_overwrite_concurrent_edit(self):
        connection = _Connection()
        repository = self.make_repository(connection)
        expected_template = {"template_id": 78}
        expected_layers = {"objects": [{"text": "原始"}]}
        self.assertTrue(repository.save_initial_template_resolution(
            1088, expected_template, expected_layers
        ))
        connection.row["resolved_layers_json"] = json.dumps({"objects": [{"text": "人工修改"}]})
        self.assertFalse(repository.save_template_resolution_if_unchanged(
            1088, expected_template, expected_layers,
            expected_template, {"objects": [{"text": "自动结果"}]},
        ))
        self.assertEqual(json.loads(connection.row["resolved_layers_json"])["objects"][0]["text"], "人工修改")

    def test_rule_service_failure_still_saves_selected_template_and_layers(self):
        class FailingDeepSeek:
            enabled = True

            def resolve(self, *_args, **_kwargs):
                raise RuntimeError("DeepSeek unavailable")

        connection = _Connection()
        repository = self.make_repository(connection)
        layers = {"objects": [{"id": "name", "type": "IText", "text": "原文字", "rules": "取姓名"}]}
        template = {
            "id": 78, "shop": "LuxeJoy", "product_id": 4, "size_unit": "in",
            "size_spec": {"selected": "12*12", "options": [{
                "id": "12*12", "label": "12*12", "layers": layers,
                "size_unit": "in", "single_side_width": 12,
                "single_side_height": 12, "bleed": 0, "spine_width": 1,
            }]},
        }
        catalog = type("Catalog", (), {"find_render_template": lambda self, **kwargs: template})()
        with tempfile.TemporaryDirectory() as directory:
            generator = TemplateImageGenerator(
                catalog, directory, order_repository=repository,
                deepseek_resolver=FailingDeepSeek(),
            )
            with patch.object(generator, "_adapt_fabric_layout_to_spine_width", side_effect=lambda _t, l: l):
                with self.assertRaisesRegex(RuntimeError, "DeepSeek unavailable"):
                    generator.generate_for_order(
                        {"订单号": "4249370992", "商品信息": {}},
                        saved_order={"id": 1088, "size_template_id": 78, "shop_id": 1},
                        upload_to_oss=False,
                    )
        self.assertEqual(json.loads(connection.row["matched_template_json"])["template_id"], 78)
        self.assertEqual(json.loads(connection.row["resolved_layers_json"])["objects"][0]["text"], "原文字")

    def test_unmatched_template_does_not_save_snapshot(self):
        repository = self.make_repository(_Connection())
        catalog = type("Catalog", (), {"find_render_template": lambda self, **kwargs: None})()
        with tempfile.TemporaryDirectory() as directory:
            generator = TemplateImageGenerator(catalog, directory, order_repository=repository)
            with self.assertRaisesRegex(RuntimeError, "未找到匹配模板"):
                generator.generate_for_order(
                    {"订单号": "4249370992"}, saved_order={"id": 1088}, upload_to_oss=False,
                )
        self.assertEqual(repository._lock.locked(), False)

    def test_render_failure_keeps_successfully_resolved_text_in_order(self):
        class DeepSeek:
            enabled = True

            def resolve(self, *_args, **_kwargs):
                return {"text_values": {"name": "客户名字"}}

        connection = _Connection()
        repository = self.make_repository(connection)
        template = {
            "id": 78, "shop": "LuxeJoy", "product_id": 4, "size_unit": "in",
            "size_spec": {"selected": "12*12", "options": [{
                "id": "12*12", "label": "12*12", "size_unit": "in",
                "single_side_width": 12, "single_side_height": 12,
                "bleed": 0, "spine_width": 1,
                "layers": {"objects": [{
                    "id": "name", "type": "IText", "text": "原文字", "rules": "取姓名"
                }]},
            }]},
        }
        catalog = type("Catalog", (), {"find_render_template": lambda self, **kwargs: template})()
        with tempfile.TemporaryDirectory() as directory:
            generator = TemplateImageGenerator(
                catalog, directory, order_repository=repository, deepseek_resolver=DeepSeek()
            )
            with patch.object(generator, "_adapt_fabric_layout_to_spine_width", side_effect=lambda _t, l: l), \
                 patch.object(generator, "_enrich_layout_font_sources", return_value=set()), \
                 patch.object(generator, "_template_dimensions", return_value={"total_width": 25, "total_height": 12}), \
                 patch.object(generator, "_render_jpeg", side_effect=RuntimeError("render failed")):
                with self.assertRaisesRegex(RuntimeError, "render failed"):
                    generator.generate_for_order(
                        {"订单号": "4249370992", "商品信息": {}},
                        saved_order={"id": 1088, "size_template_id": 78, "shop_id": 1},
                        upload_to_oss=False,
                    )
        self.assertEqual(json.loads(connection.row["matched_template_json"])["template_id"], 78)
        self.assertEqual(json.loads(connection.row["resolved_layers_json"])["objects"][0]["text"], "客户名字")


if __name__ == "__main__":
    unittest.main()

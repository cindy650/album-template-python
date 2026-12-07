import json
import tempfile
import unittest
from contextlib import contextmanager
from threading import Lock
from unittest.mock import patch

from PIL import Image

from backend.orders.repository import OrderRepository
from backend.orders.service import OrderService
from backend.templates.image_generator import TemplateImageGenerator
from backend.templates.order_resolver import TemplateSnapshotConflictError


class Connection:
    def __init__(self):
        self.row = {"size_template_id": 78, "matched_template_json": "{}", "resolved_layers_json": "{}"}

    def execute(self, sql, params=()):
        if sql.lstrip().upper().startswith("SELECT"):
            return type("Cursor", (), {"fetchone": lambda _: dict(self.row)})()
        if sql.lstrip().upper().startswith("UPDATE"):
            self.row["matched_template_json"], self.row["resolved_layers_json"] = params[:2]
            return None
        raise AssertionError(sql)

    def commit(self):
        pass


class AutomationSnapshotRetryTests(unittest.TestCase):
    def run_scenario(self, edit_during_retry):
        connection = Connection()
        repository = OrderRepository.__new__(OrderRepository)
        repository._lock = Lock()

        @contextmanager
        def connect():
            yield connection

        repository.connect = connect
        repository.upsert = lambda *_args, **_kwargs: {
            "id": 1088, "order_number": "4249370992", "shop_id": 1,
            "shop": "LuxeJoy", "size_template_id": 78, "created": True,
        }

        class DeepSeek:
            enabled = True
            calls = 0

            def resolve(self, *_args, **_kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("DeepSeek unavailable")
                if edit_during_retry:
                    connection.row["resolved_layers_json"] = json.dumps({
                        "objects": [{"id": "name", "text": "人工编辑"}]
                    })
                return {"text_values": {"name": "客户名字"}}

        deepseek = DeepSeek()
        template = {
            "id": 78, "shop": "LuxeJoy", "size_unit": "in",
            "size_spec": {"selected": "12*12", "options": [{
                "id": "12*12", "label": "12*12", "size_unit": "in",
                "single_side_width": 12, "single_side_height": 12,
                "layers": {"objects": [{"id": "name", "type": "IText",
                                        "text": "原文字", "rules": "取姓名"}]},
            }]},
        }
        catalog = type("Catalog", (), {"find_render_template": lambda self, **kw: template})()
        dimensions = {"total_width": 25, "total_height": 12}
        with tempfile.TemporaryDirectory() as directory:
            generator = TemplateImageGenerator(catalog, directory, order_repository=repository, deepseek_resolver=deepseek)
            service = OrderService(repository, template_image_generator=generator,
                                   template_image_retry_attempts=1,
                                   template_image_retry_delay_seconds=0)
            with patch.object(generator, "_adapt_fabric_layout_to_spine_width", side_effect=lambda _t, l: l), \
                 patch.object(generator, "_enrich_layout_font_sources", return_value=set()), \
                 patch.object(generator, "_template_dimensions", return_value=dimensions), \
                 patch.object(generator, "_render_jpeg", return_value=(Image.new("RGB", (1, 1)), dimensions)) as render, \
                 patch.object(service, "_notifier_for_order", return_value=None), \
                 patch("backend.orders.service.event_bus.publish"), \
                 patch.object(service, "_schedule_template_image_retry", side_effect=service._retry_template_image_generation):
                service.handle_mail_order({"订单号": "4249370992", "商品信息": {}}, uid=1)
                self.assertEqual(render.call_count, 0 if edit_during_retry else 1)
        self.assertEqual(deepseek.calls, 2)
        return json.loads(connection.row["resolved_layers_json"])["objects"][0]["text"]

    def test_service_retry_saves_successful_resolution(self):
        self.assertEqual(self.run_scenario(False), "客户名字")

    def test_service_retry_stops_if_frontend_edits_layers(self):
        self.assertEqual(self.run_scenario(True), "人工编辑")

    def test_preview_snapshot_save_preserves_manual_association_and_guards_edits(self):
        for concurrent_edit in (False, True):
            with self.subTest(concurrent_edit=concurrent_edit):
                connection = Connection()
                repository = OrderRepository.__new__(OrderRepository)
                repository._lock = Lock()

                @contextmanager
                def connect():
                    yield connection

                repository.connect = connect
                snapshot = {"template_id": 78, "manual_selection": True, "size_unit": "in",
                            "selected_size": "12*12", "single_side_width": 12,
                            "single_side_height": 12, "bleed": 0, "spine_width": 1,
                            "spine_bleed": 0}
                original_layers = {"objects": [
                    {"id": "workarea", "type": "rect", "left": 0, "top": 0, "width": 1, "height": 1},
                    {"id": "name", "type": "text", "left": 0, "top": 0, "width": 1, "text": "原文字"},
                ]}
                connection.row["matched_template_json"] = json.dumps(snapshot)
                connection.row["resolved_layers_json"] = json.dumps(original_layers)
                order = {"id": 1088, "order_number": "4249370992", "shop_id": 1,
                         "shop": "LuxeJoy", "size_template_id": 78,
                         "matched_template": snapshot, "template_json": original_layers}
                catalog = type("Catalog", (), {"find_render_template": lambda self, **kw: {"id": 78}})()
                dimensions = {"total_width": 25, "total_height": 12}

                def render(template, *_args):
                    if concurrent_edit:
                        connection.row["resolved_layers_json"] = json.dumps({"objects": [{"text": "人工编辑"}]})
                    template["_fabric_resolved_layers"] = {"objects": [{"text": "渲染图层"}]}
                    return Image.new("RGB", (1, 1)), dimensions

                with tempfile.TemporaryDirectory() as directory:
                    generator = TemplateImageGenerator(catalog, directory, order_repository=repository)
                    with patch.object(generator, "_enrich_layout_font_sources", return_value=set()), \
                         patch.object(generator, "_template_dimensions", return_value=dimensions), \
                         patch.object(generator, "_render_jpeg", side_effect=render):
                        if concurrent_edit:
                            with self.assertRaises(TemplateSnapshotConflictError):
                                generator.generate_for_order({"订单号": "4249370992"}, saved_order=order,
                                                             upload_to_oss=False)
                        else:
                            generator.generate_for_order({"订单号": "4249370992"}, saved_order=order,
                                                         upload_to_oss=False)
                self.assertEqual(json.loads(connection.row["matched_template_json"]), snapshot)
                expected = "人工编辑" if concurrent_edit else "渲染图层"
                self.assertEqual(json.loads(connection.row["resolved_layers_json"])["objects"][0]["text"], expected)


if __name__ == "__main__":
    unittest.main()

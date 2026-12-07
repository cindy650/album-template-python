import json
import unittest
from threading import Lock
from unittest.mock import MagicMock

from backend.catalog.repository import CatalogRepository


class CrossProductSizeSyncTests(unittest.TestCase):
    def setUp(self):
        self.layout = {"id": 38, "shop_id": 1, "product_id": 7}
        self.target = {"id": 91, "shop_id": 1, "product_id": 8}
        self.options = [
            {"id": 101, "size_option_id": "10*7", "label": "10*7", "layers_json": "{}"},
            {"id": 102, "size_option_id": "11*10", "label": "11*10", "layers_json": "{}"},
        ]
        self.connection = MagicMock()
        self.connection.execute.side_effect = self.execute
        self.repo = CatalogRepository.__new__(CatalogRepository)
        self.repo._lock = Lock()
        self.repo.connect = MagicMock()
        self.repo.connect.return_value.__enter__.return_value = self.connection
        self.repo.get_font_layout_size_option_status = MagicMock(return_value={})

    def execute(self, sql, params=()):
        result = MagicMock()
        if "SELECT * FROM font_layout_library" in sql:
            result.fetchone.return_value = self.layout
        elif "SELECT id, shop_id, product_id FROM size_templates" in sql:
            result.fetchone.return_value = self.target
        elif "FROM size_template_options" in sql:
            result.fetchall.return_value = self.options
        elif "FROM fonts" in sql:
            result.fetchall.return_value = []
        return result

    def test_cross_product_copy_updates_only_requested_target_option(self):
        self.assert_copy_only_requested_option()

    def test_cross_shop_copy_updates_only_requested_target_option(self):
        self.target["shop_id"] = 8
        self.assert_copy_only_requested_option()

    def assert_copy_only_requested_option(self):
        layers = {"objects": [{"id": "text-1", "text": "Example"}]}
        result = self.repo.sync_font_layout_size_options(38, {
            "size_template_id": 91,
            "items": [{"size_option_id": "10*7", "layers": layers}],
        })
        self.assertEqual(result["just_synced_size_option_ids"], ["10*7"])
        writes = [call.args for call in self.connection.execute.call_args_list
                  if "UPDATE size_template_options" in call.args[0]]
        self.assertEqual(len(writes), 1)
        self.assertEqual(writes[0][1][2:], (101, 91))
        self.assertEqual(json.loads(writes[0][1][0]), layers)
        snapshots = [call.args for call in self.connection.execute.call_args_list
                     if "INSERT INTO font_layout_size_variants" in call.args[0]]
        self.assertEqual(snapshots[0][1][:3], (38, 91, 101))
        self.assertFalse(any("UPDATE font_layout_library" in call.args[0]
                             for call in self.connection.execute.call_args_list))

    def test_shared_context_allows_cross_product_reads(self):
        self.assertEqual(self.repo._font_layout_size_context(
            self.connection, self.layout, 91), self.options)

    def test_shared_context_allows_cross_shop_reads(self):
        self.target["shop_id"] = 8
        self.assertEqual(self.repo._font_layout_size_context(
            self.connection, self.layout, 91), self.options)

    def test_cross_shop_missing_option_rejected_without_writes(self):
        self.target["shop_id"] = 8
        with self.assertRaisesRegex(LookupError, "尺寸方案不存在"):
            self.repo.sync_font_layout_size_options(38, {
                "size_template_id": 91,
                "items": [{"size_option_id": "missing", "layers": {}}],
            })
        self.assertFalse(any(call.args[0].lstrip().startswith(("UPDATE", "INSERT"))
                             for call in self.connection.execute.call_args_list))

    def test_missing_target_still_rejected(self):
        self.target = None
        with self.assertRaisesRegex(LookupError, "尺寸模板不存在"):
            self.repo._font_layout_size_context(self.connection, self.layout, 91)


if __name__ == "__main__":
    unittest.main()

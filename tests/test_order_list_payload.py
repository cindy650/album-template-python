import unittest

from backend.orders.repository import OrderRepository


class OrderListPayloadTests(unittest.TestCase):
    def test_list_select_does_not_read_template_snapshots(self):
        sql = OrderRepository._order_select(
            "ORDER BY orders.id DESC LIMIT ? OFFSET ?",
            include_template_json=False,
        )

        self.assertNotIn("orders.*", sql)
        self.assertNotIn("orders.matched_template_json", sql)
        self.assertNotIn("orders.resolved_layers_json", sql)
        self.assertIn("orders.id", sql)
        self.assertIn("orders.product_information", sql)

    def test_detail_select_keeps_template_snapshots(self):
        sql = OrderRepository._order_select(
            "WHERE orders.id = ?",
            include_template_json=True,
        )

        self.assertNotIn("orders.*", sql)
        self.assertIn("orders.matched_template_json", sql)
        self.assertIn("orders.resolved_layers_json", sql)

    def test_lightweight_row_does_not_expose_template_json(self):
        row = {
            "id": 1,
            "order_number": "4215316981",
            "product_information": "{}",
            "metadata_json": "{}",
            "wecom_preview_sent": 0,
            "order_totals_json": "{}",
            "status": 0,
        }

        result = OrderRepository.row_to_dict(row, include_template_json=False)

        self.assertNotIn("template_json", result)
        self.assertNotIn("matched_template", result)
        self.assertEqual(result["product_information"], {})

    def test_full_row_keeps_template_json_for_detail_consumers(self):
        row = {
            "id": 1,
            "order_number": "4215316981",
            "product_information": "{}",
            "metadata_json": "{}",
            "matched_template_json": '{"template_id": 12}',
            "resolved_layers_json": '{"objects": []}',
            "wecom_preview_sent": 0,
            "order_totals_json": "{}",
            "status": 0,
        }

        result = OrderRepository.row_to_dict(row)

        self.assertEqual(result["matched_template"], {"template_id": 12})
        self.assertEqual(result["template_json"], {"objects": []})


if __name__ == "__main__":
    unittest.main()

import json
import sqlite3
import unittest
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import Mock, patch

from backend.orders.repository import OrderRepository
from backend.orders.service import OrderService


class InMemoryConnection:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = lambda cursor, values: dict(
            zip((column[0] for column in cursor.description), values)
        )

    def execute(self, sql, parameters=()):
        return self.connection.execute(
            sql,
            tuple(str(value) if isinstance(value, Decimal) else value for value in parameters),
        )


class OrderTotalCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.connection = InMemoryConnection()
        self.addCleanup(self.connection.connection.close)
        self.connection.connection.executescript(
            """
            CREATE TABLE shops (id INTEGER PRIMARY KEY, settlement_currency TEXT);
            INSERT INTO shops VALUES (9, 'USD');
            INSERT INTO shops VALUES (1, 'CAD');
            CREATE TABLE order_groups (
                id INTEGER PRIMARY KEY,
                order_number TEXT, shop_id INTEGER, shop TEXT, shop_name TEXT,
                payment_method TEXT, shipping_address TEXT, totals_json TEXT,
                email_sent_at TEXT, customer_name TEXT, country TEXT,
                currency_code TEXT, subtotal_amount NUMERIC, shipping_amount NUMERIC,
                product_quantity INTEGER, source TEXT, uid INTEGER, metadata_json TEXT,
                created_at TEXT, updated_at TEXT
            );
            CREATE TABLE order_daily_statistics (
                id INTEGER PRIMARY KEY,
                shop_id INTEGER, stat_date TEXT, currency_code TEXT,
                total_amount NUMERIC, total_shipping NUMERIC,
                order_count INTEGER, product_count INTEGER,
                created_at TEXT, updated_at TEXT
            );
            CREATE TABLE order_monthly_statistics (
                id INTEGER PRIMARY KEY,
                shop_id INTEGER, stat_month TEXT, currency_code TEXT,
                total_amount NUMERIC, total_shipping NUMERIC,
                order_count INTEGER, product_count INTEGER,
                created_at TEXT, updated_at TEXT
            );
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY, order_group_id INTEGER,
                order_number TEXT, shop_id INTEGER
            );
            """
        )

    def save_group(self, totals, shop_id=9, product_quantity=1):
        return OrderRepository._ensure_order_group(
            self.connection,
            {"order_number": "4215316981", "shop_id": shop_id},
            {
                "订单总计": totals,
                "email_sent_at": "2026-10-30 05:43:57",
                "产品数量": product_quantity,
            },
            "mail-listener",
            5744,
            {"item_index": 1},
        )

    def test_item_total_populates_group_currency_shipping_and_statistics(self):
        totals = {
            "item_total": "US$72.00",
            "shipping": "US$5.99",
            "tax_total": "US$10.14",
            "order_total": "US$88.13",
        }

        self.save_group(totals)

        group = self.connection.execute("SELECT * FROM order_groups").fetchone()
        self.assertEqual(group["currency_code"], "USD")
        self.assertEqual(Decimal(str(group["subtotal_amount"])), Decimal("72.00"))
        self.assertEqual(Decimal(str(group["shipping_amount"])), Decimal("5.99"))
        self.assertEqual(json.loads(group["totals_json"]), totals)
        for table in ("order_daily_statistics", "order_monthly_statistics"):
            with self.subTest(table=table):
                stats = self.connection.execute(f"SELECT * FROM {table}").fetchone()
                self.assertIsNotNone(stats)
                self.assertEqual(stats["currency_code"], "USD")
                self.assertEqual(Decimal(str(stats["total_amount"])), Decimal("72.00"))
                self.assertEqual(Decimal(str(stats["total_shipping"])), Decimal("5.99"))
                self.assertEqual(stats["order_count"], 1)
                self.assertEqual(stats["product_count"], 1)

    def test_subtotal_has_priority_over_item_total_for_discounted_orders(self):
        self.save_group(
            {"subtotal": "CA$90.00", "item_total": "CA$100.00", "shipping": "CA$12.50"},
            shop_id=1,
        )

        group = self.connection.execute("SELECT * FROM order_groups").fetchone()
        self.assertEqual(group["currency_code"], "CAD")
        self.assertEqual(group["subtotal_amount"], 90)
        self.assertEqual(group["shipping_amount"], 12.5)

    def test_empty_subtotal_falls_back_to_item_total(self):
        for subtotal in (None, "", "   "):
            with self.subTest(subtotal=subtotal):
                self.save_group({"subtotal": subtotal, "item_total": "US$72.00"})
                group = self.connection.execute("SELECT * FROM order_groups").fetchone()
                self.assertEqual(group["currency_code"], "USD")
                self.assertEqual(group["subtotal_amount"], 72)
                for table in (
                    "order_groups", "order_daily_statistics", "order_monthly_statistics"
                ):
                    self.connection.execute(f"DELETE FROM {table}")

    def test_zero_subtotal_does_not_fall_back_to_item_total(self):
        self.save_group({"subtotal": "US$0.00", "item_total": "US$72.00"})

        group = self.connection.execute("SELECT * FROM order_groups").fetchone()
        self.assertEqual(group["currency_code"], "USD")
        self.assertEqual(group["subtotal_amount"], 0)

    def test_item_total_still_obeys_shop_settlement_currency(self):
        self.save_group({"item_total": "CA$72.00", "shipping": "CA$5.99"})

        group = self.connection.execute("SELECT * FROM order_groups").fetchone()
        self.assertEqual(group["currency_code"], "CAD")
        self.assertIsNone(group["subtotal_amount"])
        self.assertIsNone(group["shipping_amount"])

    def test_multi_item_order_counts_totals_only_once(self):
        totals = {"item_total": "US$72.00", "shipping": "US$5.99"}

        first_id = self.save_group(totals, product_quantity=3)
        second_id = self.save_group(totals, product_quantity=3)

        self.assertEqual(first_id, second_id)
        for table in ("order_daily_statistics", "order_monthly_statistics"):
            with self.subTest(table=table):
                stats = self.connection.execute(f"SELECT * FROM {table}").fetchall()
                self.assertEqual(len(stats), 1)
                self.assertEqual(stats[0]["total_amount"], 72)
                self.assertEqual(stats[0]["order_count"], 1)
                self.assertEqual(stats[0]["product_count"], 3)

    def test_summary_uses_item_total_and_saved_daily_monthly_statistics(self):
        group_id = self.save_group({"item_total": "US$72.00", "shipping": "US$5.99"})
        self.connection.execute(
            "INSERT INTO orders VALUES (?, ?, ?, ?)", (833, group_id, "4215316981", 9)
        )
        repository = OrderRepository.__new__(OrderRepository)

        @contextmanager
        def connect():
            yield self.connection

        repository.connect = connect
        service = OrderService(repository)
        notifier = Mock()
        notifier.notify_order_summary.return_value = {"ok": True, "status": "sent"}

        with patch.object(service, "_notifier_for_order", return_value=notifier):
            result = service._send_new_order_summary(
                {}, {"id": 833, "shop_id": 9, "created": True}, {"item_index": 1}
            )

        self.assertTrue(result["ok"])
        content = notifier.notify_order_summary.call_args.args[0]
        self.assertIn("金额 : 72 / 72 / 72 USD", content)
        self.assertIn("运费 : 5 / 5 / 5 USD", content)
        self.assertIn("订单数量 : 1 / 1", content)
        self.assertIn("产品数量 : 1 / 1", content)


if __name__ == "__main__":
    unittest.main()

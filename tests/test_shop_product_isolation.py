"""Opt-in integration coverage against the disposable local MySQL clone."""

import json
import os
import unittest
from pathlib import Path
from uuid import uuid4


@unittest.skipUnless(os.getenv("ALBUM_TEST_LOCAL_CLONE") == "1", "requires the local clone")
class ShopProductIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from run_backend import configure_development
        configure_development(Path("D:/mysql-album-3307/root-client.ini"))
        from backend.main import app
        from backend.context import catalog_repository
        from fastapi.testclient import TestClient
        cls.repo = catalog_repository
        cls.client = TestClient(app)
        with cls.repo.connect() as connection:
            cls.shops = [dict(r) for r in connection.execute(
                "SELECT id, product_names_json FROM shops ORDER BY id LIMIT 2"
            ).fetchall()]
        assert len(cls.shops) == 2

    def setUp(self):
        self.created = []
        self.name = "__local_shop_isolation_" + uuid4().hex

    def tearDown(self):
        for product_id in reversed(self.created):
            response = self.client.delete(f"/api/v1/products/{product_id}")
            self.assertEqual(response.status_code, 200)

    def create(self, index, **overrides):
        shop = self.shops[index]
        response = self.client.post("/api/v1/products", json={
            "shop_id": shop["id"], "name": self.name,
            # Reuse a known shop name so the test does not alter shop metadata.
            "product_names": [json.loads(shop["product_names_json"])[0]],
            "common_spec_values": [{"id": "test", "label": "test", "unit": "mm"}],
            **overrides,
        })
        self.assertEqual(response.status_code, 201, response.text)
        product = response.json()["data"]
        self.created.append(product["id"])
        return product

    def test_same_name_is_independent_and_updates_stay_in_one_shop(self):
        first, second = self.create(0), self.create(1)
        self.assertNotEqual(first["id"], second["id"])
        self.assertNotEqual(first["shop_id"], second["shop_id"])
        response = self.client.patch(f"/api/v1/products/{first['id']}", json={
            "spine_width_mode": "formula",
            "spine_width_formula": {"unit": "cm", "paper_thickness": 0.3, "fixed_width": 1, "spine_bleed": 0},
            "common_spec_values": [{"id": "changed", "label": "changed", "unit": "in"}],
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["spine_width_mode"], "formula")
        self.assertEqual(self.client.get(f"/api/v1/products/{second['id']}").json()["data"], second)
        listed = self.client.get("/api/v1/products", params={"shop_id": first["shop_id"], "search": self.name}).json()["data"]["items"]
        self.assertEqual([p["id"] for p in listed], [first["id"]])

    def test_rejects_reassignment_and_multi_shop_sharing(self):
        product = self.create(0)
        for payload in ({"shop_id": self.shops[1]["id"]}, {"shop_ids": [s["id"] for s in self.shops]}):
            response = self.client.patch(f"/api/v1/products/{product['id']}", json=payload)
            self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.client.get(f"/api/v1/products/{product['id']}").json()["data"], product)

    def test_rejects_duplicate_product_in_same_shop(self):
        product = self.create(0)
        response = self.client.post("/api/v1/products", json={
            "shop_id": product["shop_id"], "name": product["name"],
            "product_names": product["product_names"],
        })
        self.assertEqual(response.status_code, 409, response.text)

    def test_rejects_template_owned_by_another_shops_product(self):
        product = self.create(0)
        response = self.client.post("/api/v1/size-templates", json={
            "shop_id": self.shops[1]["id"], "product_id": product["id"],
            "name": self.name, "display_unit": "mm",
        })
        self.assertEqual(response.status_code, 400, response.text)

    def test_page_settings_persist_without_common_specs(self):
        product = self.create(0)
        response = self.client.patch(f"/api/v1/products/{product['id']}", json={
            "common_spec_values": [], "page_count": 60, "page_count_options": [60, 120],
        })
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.client.get(f"/api/v1/products/{product['id']}").json()["data"]
        self.assertEqual(saved["page_count"], 60)
        self.assertEqual(saved["page_count_options"], [60, 120])
        self.assertEqual(saved["common_spec_values"], [])

        response = self.client.patch(f"/api/v1/products/{product['id']}", json={"description": "keep pages"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["data"]["page_count_options"], [60, 120])
        response = self.client.patch(f"/api/v1/products/{product['id']}", json={"page_count": None, "page_count_options": []})
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.client.get(f"/api/v1/products/{product['id']}").json()["data"]
        self.assertIsNone(saved["page_count"])
        self.assertEqual(saved["page_count_options"], [])

    def test_new_product_saves_page_settings_without_specs(self):
        product = self.create(0, page_count=80, page_count_options=[40, 80], common_spec_values=[])
        self.assertEqual(product["page_count"], 80)
        self.assertEqual(product["page_count_options"], [40, 80])
        self.assertEqual(product["common_spec_values"], [])
        response = self.client.patch(f"/api/v1/products/{product['id']}", json={"page_count_options": [0]})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(f"/api/v1/products/{product['id']}").json()["data"], product)

    def test_spine_modes_can_be_changed_on_existing_product(self):
        product = self.create(0)
        modes = [
            {"spine_width_mode": "formula", "spine_width_formula": {"unit": "cm", "paper_thickness": 0.3, "fixed_width": 1}},
            {"spine_width_mode": "page_count_table", "spine_width_page_rules": {"unit": "mm", "items": [{"page_count": 10, "spine_width": 3}]}},
            {"spine_width_mode": "range"},
        ]
        for payload in modes:
            response = self.client.patch(f"/api/v1/products/{product['id']}", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["data"]["spine_width_mode"], payload["spine_width_mode"])


if __name__ == "__main__":
    unittest.main()

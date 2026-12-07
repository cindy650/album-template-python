"""Split shared products by shop. Run --env dev first; migrations never run at startup."""

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path

from backend.database import connection_scope, table_columns, table_names


OWNED_TABLES = (
    "size_templates", "font_layout_library", "inner_page_templates",
    "inner_page_font_layout_library",
)
MAPPING_TABLE = "product_shop_migration_map"


def fingerprint(connection, table, exclude=()):
    columns = [r["name"] for r in table_columns(connection, table) if r["name"] not in exclude]
    hashes = []
    count = 0
    # SQL hashes avoid transferring the large historical order JSON documents.
    fields = ", ".join(f"`{column}`" for column in columns)
    for row in connection.execute(
        f"SELECT SHA2(CAST(JSON_ARRAY({fields}) AS CHAR CHARACTER SET utf8mb4), 256) AS digest FROM `{table}`"
    ).fetchall():
        hashes.append(row["digest"])
        count += 1
    digest = hashlib.sha256("\n".join(sorted(hashes)).encode()).hexdigest()
    return {"count": count, "sha256": digest}


def inventory(connection):
    tables = set(table_names(connection))
    excluded = {"products", "product_names", "product_shops", MAPPING_TABLE}
    return {
        table: fingerprint(connection, table, ("product_id",) if table in OWNED_TABLES else ())
        for table in sorted(tables - excluded)
    }


def plan(connection):
    products = [dict(r) for r in connection.execute("SELECT * FROM products ORDER BY id").fetchall()]
    shops = {r["id"] for r in connection.execute("SELECT id FROM shops").fetchall()}
    pairs = defaultdict(set)
    for r in connection.execute("SELECT product_id, shop_id FROM product_shops").fetchall():
        pairs[r["product_id"]].add(r["shop_id"])
    existing_tables = set(table_names(connection))
    owned = [table for table in OWNED_TABLES if table in existing_tables]
    for table in owned:
        for r in connection.execute(
            f"SELECT DISTINCT product_id, shop_id FROM `{table}` WHERE product_id IS NOT NULL"
        ).fetchall():
            if r["shop_id"] not in shops:
                raise ValueError(f"{table}: unknown shop for product {r['product_id']}; migration stopped")
            pairs[r["product_id"]].add(r["shop_id"])
    known_products = {r["id"] for r in products}
    if set(pairs) - known_products:
        raise ValueError("Some templates reference missing products; migration stopped")
    for product in products:
        if product.get("shop_id") is not None:
            pairs[product["id"]].add(product["shop_id"])
        if not pairs[product["id"]] or pairs[product["id"]] - shops:
            raise ValueError(f"Product {product['id']} has no valid shop; migration stopped")
    return products, pairs, owned


def migrate(connection):
    products, pairs, owned = plan(connection)
    before = inventory(connection)
    columns = {r["name"] for r in table_columns(connection, "products")}
    if "shop_id" not in columns:
        connection.execute("ALTER TABLE products ADD COLUMN shop_id INT NULL")
    # Replace only the old global name uniqueness. Preserve all other indexes.
    indexes = defaultdict(list)
    for r in connection.execute("SHOW INDEX FROM products").fetchall():
        if not r["Non_unique"] and r["Key_name"] != "PRIMARY":
            indexes[r["Key_name"]].append((r["Seq_in_index"], r["Column_name"]))
    for name, fields in indexes.items():
        if [field for _, field in sorted(fields)] == ["name"]:
            connection.execute(f"ALTER TABLE products DROP INDEX `{name}`")
    if "uq_products_shop_name" not in indexes:
        connection.execute("ALTER TABLE products ADD UNIQUE KEY uq_products_shop_name (shop_id, name)")
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {MAPPING_TABLE} (
        source_product_id INT NOT NULL,
        shop_id INT NOT NULL,
        product_id INT NOT NULL,
        PRIMARY KEY (source_product_id, shop_id),
        UNIQUE KEY uq_shop_product_migration_target (product_id)
    ) ENGINE=InnoDB""")
    connection.commit()

    mapping = []
    try:
        connection.execute("START TRANSACTION")
        for source in products:
            source_id = source["id"]
            names = [dict(r) for r in connection.execute(
                "SELECT * FROM product_names WHERE product_id = ? ORDER BY id", (source_id,)
            ).fetchall()]
            keep_shop = source.get("shop_id") or min(pairs[source_id])
            for shop_id in sorted(pairs[source_id]):
                if shop_id == keep_shop:
                    target_id = source_id
                    connection.execute("UPDATE products SET shop_id = ? WHERE id = ?", (shop_id, source_id))
                else:
                    values = {k: v for k, v in source.items() if k not in {"id", "shop_id"}}
                    values["shop_id"] = shop_id
                    fields = ", ".join(f"`{k}`" for k in values)
                    placeholders = ", ".join("?" for _ in values)
                    cursor = connection.execute(
                        f"INSERT INTO products ({fields}) VALUES ({placeholders})", tuple(values.values())
                    )
                    target_id = cursor.lastrowid
                    for row in names:
                        copy = {k: v for k, v in row.items() if k not in {"id", "product_id"}}
                        copy["product_id"] = target_id
                        fields = ", ".join(f"`{k}`" for k in copy)
                        connection.execute(
                            f"INSERT INTO product_names ({fields}) VALUES ({', '.join('?' for _ in copy)})",
                            tuple(copy.values()),
                        )
                    connection.execute(
                        "UPDATE product_shops SET product_id = ? WHERE product_id = ? AND shop_id = ?",
                        (target_id, source_id, shop_id),
                    )
                connection.execute(
                    "INSERT IGNORE INTO product_shops (product_id, shop_id, created_at) VALUES (?, ?, ?)",
                    (target_id, shop_id, source["created_at"]),
                )
                for table in owned:
                    connection.execute(
                        f"UPDATE `{table}` SET product_id = ? WHERE product_id = ? AND shop_id = ?",
                        (target_id, source_id, shop_id),
                    )
                # Existing mapping records describe the original migration, not a later rerun.
                if not source.get("shop_id"):
                    connection.execute(
                        f"INSERT INTO {MAPPING_TABLE} VALUES (?, ?, ?)", (source_id, shop_id, target_id)
                    )
                mapping.append({"source_product_id": source_id, "shop_id": shop_id, "product_id": target_id})
                saved = dict(connection.execute("SELECT * FROM products WHERE id = ?", (target_id,)).fetchone())
                for key, value in source.items():
                    if key not in {"id", "shop_id"} and saved[key] != value:
                        raise ValueError(f"Product property changed unexpectedly: {source_id}/{shop_id}/{key}")
                saved_names = [dict(r) for r in connection.execute(
                    "SELECT * FROM product_names WHERE product_id = ? ORDER BY id", (target_id,)
                ).fetchall()]
                strip = lambda rows: [{k: v for k, v in r.items() if k not in {"id", "product_id"}} for r in rows]
                if strip(saved_names) != strip(names):
                    raise ValueError(f"Product names changed unexpectedly: {source_id}/{shop_id}")

        after = inventory(connection)
        if before != after:
            raise ValueError("An order, template, specification, layer, or other preserved record changed; rolling back")
        for table in owned:
            invalid = connection.execute(
                f"SELECT COUNT(*) AS n FROM `{table}` t JOIN products p ON p.id=t.product_id WHERE t.shop_id <> p.shop_id"
            ).fetchone()["n"]
            if invalid:
                raise ValueError(f"Product/shop ownership mismatch in {table}")
        invalid = connection.execute("""SELECT COUNT(*) AS n FROM products p
            LEFT JOIN product_shops ps ON ps.product_id=p.id
            WHERE ps.shop_id IS NULL OR ps.shop_id<>p.shop_id""").fetchone()["n"]
        if invalid:
            raise ValueError("Product/shop links failed validation")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise

    connection.execute("ALTER TABLE products MODIFY shop_id INT NOT NULL")
    foreign_keys = connection.execute("""SELECT CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE
        WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME='products' AND COLUMN_NAME='shop_id'
          AND REFERENCED_TABLE_NAME='shops'""").fetchall()
    if not foreign_keys:
        connection.execute("ALTER TABLE products ADD CONSTRAINT fk_products_shop FOREIGN KEY (shop_id) REFERENCES shops(id) ON DELETE RESTRICT")
    shop_indexes = {r["Key_name"] for r in connection.execute("SHOW INDEX FROM product_shops").fetchall()}
    if "uq_product_shops_product" not in shop_indexes:
        connection.execute("ALTER TABLE product_shops ADD UNIQUE KEY uq_product_shops_product (product_id)")
    connection.commit()
    return {"mapping": mapping, "preserved_tables": after, "data_integrity": "passed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", choices=("dev", "prod"), default="dev")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup-file", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.env == "dev":
        from run_backend import configure_development
        configure_development(Path("D:/mysql-album-3307/root-client.ini"))
    from backend.config import settings
    with connection_scope(settings.mysql_url) as connection:
        target = dict(connection.execute("SELECT DATABASE() AS db, @@port AS port").fetchone())
        if args.env == "dev" and target != {"db": "dcjt_local_clone", "port": 3307}:
            raise SystemExit("Refusing to migrate an unexpected development database")
        products, pairs, _ = plan(connection)
        print(json.dumps({"target": target, "before_products": len(products),
                          "after_products": sum(len(v) for v in pairs.values())}))
        if not args.apply:
            return
        if not args.backup_file or not args.backup_file.is_file() or args.backup_file.stat().st_size == 0:
            raise SystemExit("A completed pre-migration SQL backup is required via --backup-file")
        report = {"target": target, "backup_file": str(args.backup_file), **migrate(connection)}
        if args.report:
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({"data_integrity": report["data_integrity"], "mapped_products": len(report["mapping"])}))


if __name__ == "__main__":
    main()

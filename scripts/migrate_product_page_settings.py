"""Add independent product page settings, preserving common specifications."""

import argparse
import json
from pathlib import Path

from backend.database import connection_scope, table_columns
from scripts.migrate_shop_products import fingerprint


def inherited_pages(raw):
    specs = json.loads(raw or "[]")
    first = specs[0] if isinstance(specs, list) and specs and isinstance(specs[0], dict) else {}
    count = first.get("pageCount", first.get("page_count"))
    options = first.get("pageCountOptions", first.get("page_count_options", []))
    valid = lambda n: isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0 and int(n) == n
    return (int(count) if valid(count) else None,
            [int(n) for n in options if valid(n)] if isinstance(options, list) else [])


def migrate(connection):
    new_columns = {"page_count": "INT NULL", "page_count_options_json": "LONGTEXT NULL"}
    before = fingerprint(connection, "products", tuple(new_columns))
    existing = {row["name"] for row in table_columns(connection, "products")}
    added = [name for name in new_columns if name not in existing]
    for name in added:
        connection.execute(f"ALTER TABLE products ADD COLUMN {name} {new_columns[name]}")
    connection.commit()
    try:
        for row in connection.execute("SELECT id, common_spec_values_json FROM products").fetchall():
            count, options = inherited_pages(row["common_spec_values_json"])
            values = {"page_count": count, "page_count_options_json": json.dumps(options)}
            if added:
                connection.execute(
                    "UPDATE products SET " + ", ".join(f"{column} = ?" for column in added) + " WHERE id = ?",
                    (*[values[column] for column in added], row["id"]),
                )
        after = fingerprint(connection, "products", tuple(new_columns))
        if before != after:
            raise ValueError("Existing product fields changed unexpectedly")
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return {"added_columns": added, "preserved_product_data": after}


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
            raise SystemExit("Unexpected development database")
        if not args.apply:
            print(json.dumps({"target": target, "mode": "check"}))
            return
        if not args.backup_file or not args.backup_file.is_file() or not args.backup_file.stat().st_size:
            raise SystemExit("A completed SQL backup is required")
        report = {"target": target, **migrate(connection)}
        if args.report:
            args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report))


if __name__ == "__main__":
    main()

"""Read-only replay of order/product/template selection before catalog migration."""
import argparse
from collections import Counter
from contextlib import contextmanager, redirect_stdout
import io
import json
from pathlib import Path

from backend.database import connection_scope, table_columns
from backend.catalog.repository import CatalogRepository
from backend.catalog.mail_product_resolver import MailProductResolver
from backend.orders.repository import OrderRepository


class ReadOnlyConnection:
    mysql = True

    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, params=()):
        if sql.lstrip().split()[0].upper() not in {"SELECT", "SHOW", "DESCRIBE"}:
            raise AssertionError("Replay attempted to write to the database")
        return self.connection.execute(sql, params)


def check(connection):
    readonly = ReadOnlyConnection(connection)
    repo = CatalogRepository.__new__(CatalogRepository)

    @contextmanager
    def connect():
        yield readonly

    repo.connect = connect
    # Only the local, deterministic template selector is called. No AI, intake,
    # notifications, upserts, or state transitions are allowed in this replay.
    resolver = MailProductResolver(repo, None)
    owner_column = "shop_id" if "shop_id" in {r["name"] for r in table_columns(readonly,"products")} else "NULL AS shop_id"
    products = {row["id"]: dict(row) for row in readonly.execute(
        f"SELECT id, {owner_column}, name, template_marker, specification_field FROM products"
    ).fetchall()}
    owners = {}
    for row in readonly.execute("SELECT product_id,shop_id FROM product_shops").fetchall():
        owners.setdefault(row["product_id"],set()).add(row["shop_id"])

    def owned_by(product, shop_id):
        return (product["shop_id"] == shop_id if product["shop_id"] is not None
                else shop_id in owners.get(product["id"],set()))
    templates = {row["id"]: dict(row) for row in readonly.execute(
        "SELECT id, shop_id, product_id, template_name FROM size_templates"
    ).fetchall()}
    orders = readonly.execute("""SELECT id, shop_id, shop, shop_name, product,
        product_information, size_template_id FROM orders ORDER BY id""").fetchall()
    totals, problems, differences, associations = Counter(), [], [], []
    for order in orders:
        info = json.loads(order["product_information"] or "{}")
        if not isinstance(info, dict):
            problems.append({"order_id": order["id"], "reason": "invalid_product_information"})
            continue
        exact = repo.find_product_name_for_shop(order["product"], order["shop"], order["shop_name"])
        totals["orders"] += 1
        if exact:
            totals["known_product"] += 1
            product = products[exact["product_id"]]
            if not owned_by(product,order["shop_id"]) or exact["shop_id"] != order["shop_id"]:
                problems.append({"order_id": order["id"], "reason": "cross_shop_product"})
            with redirect_stdout(io.StringIO()):
                match = resolver._match_template_for_product(exact, info)
            template_id = match.get("size_template_id")
            if template_id:
                totals["mail_template_matched"] += 1
                chosen = templates[template_id]
                if chosen["product_id"] != exact["product_id"] or chosen["shop_id"] != order["shop_id"]:
                    problems.append({"order_id":order["id"], "reason":"cross_shop_or_product_template"})
            else:
                totals["known_product_without_unique_template"] += 1
        else:
            totals["unknown_product_no_external_ai"] += 1
            template_id = None
        # This is the repository fallback used at order intake if mail matching
        # did not supply a template ID. Both branches are tested read-only.
        fallback = OrderRepository._resolve_product_link(
            readonly, order["shop"], order["product"], order["shop_name"], info)
        effective = template_id or (fallback or {}).get("size_template_id")
        associations.append({"order_id":order["id"],"mail_template_id":template_id,
                             "fallback_template_id":(fallback or {}).get("size_template_id"),
                             "effective_template_id":effective})
        if fallback and fallback["shop_id"] != order["shop_id"]:
            problems.append({"order_id":order["id"],"reason":"cross_shop_intake_fallback"})
        if effective:
            totals["effective_template_matched"] += 1
            if templates[effective]["shop_id"] != order["shop_id"]:
                problems.append({"order_id":order["id"],"reason":"cross_shop_effective_template"})
        if effective == order["size_template_id"]:
            totals["same_as_saved_association"] += 1
        else:
            totals["different_from_saved_association"] += 1
            differences.append({"order_id":order["id"],"saved_template_id":order["size_template_id"],
                                "replayed_template_id":effective})

    shops = readonly.execute("SELECT id, shop, shop_name FROM shops").fetchall()
    for shop in shops:
        candidates = repo.list_mail_product_candidates(shop["shop"],shop["shop_name"])
        for item in candidates:
            totals["shop_product_candidates_checked"] += 1
            if item["shop_id"] != shop["id"] or not owned_by(products[item["product_id"]],shop["id"]):
                problems.append({"shop_id":shop["id"],"reason":"cross_shop_product_candidate"})
    if orders:
        assert repo.find_product_name_for_shop(orders[0]["product"], "__nonexistent_shop_probe__") is None
        assert repo.list_mail_product_candidates("__nonexistent_shop_probe__") == []
    # An old manual association can legitimately differ from today's configured
    # rules. Never silently label those differences as successful regression.
    return {"read_only":True,"counts":dict(totals),"isolation_errors":problems,
            "historical_differences":differences,"all_associations_unchanged":not differences,
            "associations":associations,
            "shop_isolation_passed":not problems,
            "not_tested":["live_email_intake","external_ai_classification","image_generation","notifications"]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report",type=Path)
    args=parser.parse_args()
    from run_backend import configure_development
    configure_development(Path("D:/mysql-album-3307/root-client.ini"))
    from backend.config import settings
    with connection_scope(settings.mysql_url) as connection:
        target=dict(connection.execute("SELECT DATABASE() AS db, @@port AS port").fetchone())
        if target != {"db":"dcjt_local_clone","port":3307}:
            raise SystemExit("This replay only runs against the local clone")
        connection.execute("SET SESSION TRANSACTION READ ONLY")
        connection.execute("START TRANSACTION READ ONLY")
        report={"target":target,**check(connection)}
        connection.rollback()
    if args.report:
        args.report.write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k not in {"historical_differences","associations"}},ensure_ascii=True))


if __name__ == "__main__":
    main()

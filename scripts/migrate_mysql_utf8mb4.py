"""Convert order text columns to utf8mb4 for full Unicode support.

This is an explicit deployment migration.  It is intentionally not called by
application startup: changing table character sets can lock a table and must
never happen implicitly while the service is importing.
"""

from backend.config import settings
from backend.database import connection_scope, table_exists


TABLES = ("order_groups", "orders")


def migrate() -> None:
    with connection_scope(settings.mysql_url) as connection:
        for table in TABLES:
            if not table_exists(connection, table):
                print(f"[数据库迁移] {table} 不存在，跳过", flush=True)
                continue
            connection.execute(
                f"ALTER TABLE `{table}` CONVERT TO CHARACTER SET utf8mb4 "
                "COLLATE utf8mb4_unicode_ci"
            )
            print(f"[数据库迁移] {table} 已转换为 utf8mb4", flush=True)


if __name__ == "__main__":
    migrate()

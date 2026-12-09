"""Start the backend with --env dev (local clone) or --env prod (.env)."""

import argparse
import configparser
import os
from pathlib import Path
from urllib.parse import quote


def configure_development(client_file: Path):
    client = configparser.ConfigParser(interpolation=None)
    if not client.read(client_file, encoding="utf-8"):
        raise SystemExit(f"MySQL client configuration not found: {client_file}")
    password = client.get("client", "password")
    instance_dir = client_file.resolve().parent
    os.environ.update({
        "DATABASE_URL": (
            f"mysql://root:{quote(password, safe='')}@127.0.0.1:3307/"
            "dcjt_local_clone?charset=utf8mb4"
        ),
        "MYSQL_HOST": "127.0.0.1",
        "MYSQL_PORT": "3307",
        "MYSQL_USER": "root",
        "MYSQL_PASSWORD": password,
        "MYSQL_DATABASE": "dcjt_local_clone",
        "MYSQL_CHARSET": "utf8mb4",
        "AUTO_START_MAIL_LISTENER": "false",
        "WECOM_NOTIFICATIONS_ENABLED": "false",
        "QQ_USER": "",
        "QQ_AUTH_CODE": "",
        "OSS_ACCESS_KEY_ID": "",
        "OSS_ACCESS_KEY_SECRET": "",
        "ORDER_FILES_DIR": str(instance_dir / "generated_orders"),
        "WECOM_ORDER_INFO_IMAGE_DIR": str(instance_dir / "generated_orders"),
        "TEMPLATE_IMPORT_DIR": str(instance_dir / "template_imports"),
        "FONT_LAYOUT_PREVIEW_DIR": str(instance_dir / "font_layout_previews"),
    })


def check_environment(profile: str):
    from backend.config import settings
    from backend.context import file_storage_service, order_repository, order_service
    from backend.database import dispose_pools

    try:
        with order_repository.connect() as connection:
            row = connection.execute("SELECT DATABASE() AS db, @@port AS port").fetchone()
        if profile == "dev":
            if row["db"] != "dcjt_local_clone" or int(row["port"]) != 3307:
                raise SystemExit("The backend did not connect to the expected local clone")
            if (settings.auto_start_mail_listener
                    or order_service.wecom_notifications_enabled
                    or file_storage_service.configured):
                raise SystemExit("Development external-service isolation check failed")
        print(f"Database check passed: {row['db']} (port {row['port']})", flush=True)
    finally:
        dispose_pools()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", choices=("dev", "prod"), default="prod")
    parser.add_argument("--port", type=int, help="Override the backend HTTP port")
    parser.add_argument("--check", action="store_true", help="Check configuration and exit")
    parser.add_argument(
        "--mysql-client-file", type=Path,
        default=Path("E:/mysql-album-3307/root-client.ini"),
        help="Local MySQL client configuration (dev only)",
    )
    args = parser.parse_args()

    # Settings are initialized on import; apply the selected profile first.
    if args.env == "dev":
        configure_development(args.mysql_client_file)
        print("Environment: dev; MySQL: 127.0.0.1:3307/dcjt_local_clone", flush=True)
        print("Automatic mail polling, WeCom notifications and OSS writes are disabled.", flush=True)
    else:
        print("Environment: prod; loading existing .env and environment variables", flush=True)

    from backend.config import settings  # noqa: F401; load .env before HTTP options

    if args.check:
        check_environment(args.env)
        return

    import uvicorn
    host = "127.0.0.1" if args.env == "dev" else os.getenv("BACKEND_HOST", "127.0.0.1")
    port = args.port if args.port is not None else (
        8000 if args.env == "dev" else int(os.getenv("BACKEND_PORT", "8000"))
    )
    uvicorn.run(
        "backend.main:app",
        host=host,
        port=port,
        reload=(args.env == "prod" and os.getenv("BACKEND_RELOAD", "false").lower()
                in {"1", "true", "yes", "on"}),
        timeout_graceful_shutdown=2,
    )


if __name__ == "__main__":
    main()

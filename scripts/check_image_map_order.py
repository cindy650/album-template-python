"""Replay a saved order template locally; SELECTs only, no order workflow."""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree

from backend.config import settings
from backend.database import connect, dispose_pools
from backend.templates.image_map_renderer import ImageMapHeadlessRenderer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("order_number")
    parser.add_argument("--dpi", type=float, default=96)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    connection = connect(settings.mysql_url, retry_attempts=2, connect_timeout_seconds=5)
    try:
        connection.execute("START TRANSACTION READ ONLY")
        rows = connection.execute(
            "SELECT id, status, size_template_id, matched_template_json, resolved_layers_json "
            "FROM orders WHERE order_number = ?",
            (args.order_number,),
        ).fetchall()
        snapshots = []
        for row in rows:
            template = json.loads(row["matched_template_json"] or "{}")
            product_id = template.get("product_id")
            if product_id is None and row["size_template_id"] is not None:
                linked = connection.execute(
                    "SELECT product_id FROM size_templates WHERE id = ?",
                    (row["size_template_id"],),
                ).fetchone()
                product_id = linked["product_id"] if linked else None
            product = connection.execute(
                "SELECT use_safe_distance, cover_safe_distance_json, "
                "spine_safe_distance_json, back_cover_safe_distance_json "
                "FROM products WHERE id = ?", (product_id,),
            ).fetchone() if product_id is not None else None
            snapshots.append((dict(row), dict(product) if product else None))
    finally:
        connection.rollback()
        connection.close()
        dispose_pools()
    if not snapshots:
        raise RuntimeError("Order not found")

    renderer = ImageMapHeadlessRenderer(settings.project_root, dpi=args.dpi, timeout_seconds=180)
    try:
        for row, product in snapshots:
            document = json.loads(row["resolved_layers_json"] or "{}")
            if not document.get("objects") and not document.get("layers"):
                raise RuntimeError(f"Order item {row['id']} has no saved layer document")
            destination = args.output_dir.resolve() / str(row["id"])
            destination.mkdir(parents=True, exist_ok=True)
            (destination / "input.json").write_text(
                json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8",
            )
            distances = {
                key.removesuffix("_json"): json.loads(product[key] or "{}")
                for key in ("cover_safe_distance_json", "spine_safe_distance_json", "back_cover_safe_distance_json")
            } if product else None
            use_safe = bool(product["use_safe_distance"]) if product else None
            summary = {"order_number": args.order_number, "order_item_id": row["id"],
                       "status_read": row["status"], "dpi": args.dpi, "outputs": []}
            for fmt in ("jpg", "png"):
                result = renderer.render(
                    output_path=destination / f"preview.{fmt}", output_format=fmt,
                    layout=document, include_svg=True, include_text_to_svg=True,
                    safe_distances=distances, use_safe_distance=use_safe,
                    order_number=args.order_number,
                )
                for key, name in (("svg", "preview.svg"), ("text_to_svg", "preview.text-to-svg.svg")):
                    ElementTree.fromstring(result[key])
                    (destination / name).write_text(result[key], encoding="utf-8")
                summary["outputs"].append({"format": fmt, "width": result["width"],
                                           "height": result["height"], "warnings": result["warnings"]})
            (destination / "result.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8",
            )
            print(json.dumps(summary, ensure_ascii=True), flush=True)
    finally:
        renderer.close()


if __name__ == "__main__":
    main()

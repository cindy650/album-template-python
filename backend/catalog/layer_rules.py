"""Copy only rules between unambiguously identified layers in size options."""

from copy import deepcopy
from collections import Counter
from typing import Any


def layer_index(document: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = {}

    def visit(objects):
        if not isinstance(objects, list):
            return
        for obj in objects:
            if not isinstance(obj, dict) or obj.get("id") == "workarea":
                continue
            layer_id = obj.get("id")
            if isinstance(layer_id, str) and layer_id:
                index.setdefault(layer_id, []).append(obj)
            visit(obj.get("objects"))

    visit(document.get("objects"))
    return index


def collect_layer_rules(document, overrides=None):
    """Resolve submitted rules against saved source identities, without mutation."""
    index = layer_index(document)
    candidates = overrides if overrides is not None else [
        {"id": layer_id, "rules": objects[0].get("rules")}
        for layer_id, objects in index.items()
    ]
    counts = Counter(item["id"] for item in candidates)
    rules, skipped, seen = [], [], set()
    for item in candidates:
        layer_id = item["id"]
        if layer_id in seen:
            continue
        seen.add(layer_id)
        objects = index.get(layer_id, [])
        reason = None
        if not objects:
            reason = "source_layer_not_found"
        elif len(objects) != 1 or counts[layer_id] != 1:
            reason = "source_duplicate_id"
        elif not isinstance(item.get("rules"), str) or not item["rules"].strip():
            reason = "empty_rules"
        elif not isinstance(objects[0].get("type"), str) or not objects[0]["type"]:
            reason = "source_type_missing"
        if reason:
            skipped.append({"layer_id": layer_id, "reason": reason})
        else:
            rules.append({"id": layer_id, "type": objects[0]["type"], "rules": item["rules"]})
    return rules, skipped


def apply_layer_rules(document, rules):
    """Return an independent document; only matched objects' rules may change."""
    result = deepcopy(document)
    index = layer_index(result)
    synced_ids, skipped = [], []
    updated_count = 0
    for rule in rules:
        objects = index.get(rule["id"], [])
        reason = None
        if not objects:
            reason = "target_layer_not_found"
        elif len(objects) != 1:
            reason = "target_duplicate_id"
        elif str(objects[0].get("type", "")).casefold() != rule["type"].casefold():
            reason = "type_mismatch"
        if reason:
            skipped.append({"layer_id": rule["id"], "reason": reason})
            continue
        if objects[0].get("rules") != rule["rules"]:
            objects[0]["rules"] = rule["rules"]
            updated_count += 1
        synced_ids.append(rule["id"])
    return result, {
        "synced_count": len(synced_ids),
        "updated_count": updated_count,
        "unchanged_count": len(synced_ids) - updated_count,
        "synced_layer_ids": synced_ids,
        "skipped": skipped,
    }

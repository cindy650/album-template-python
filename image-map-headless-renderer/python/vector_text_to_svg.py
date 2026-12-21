"""Convert SVG text layers into pure vector paths via Chromium PDF + PyMuPDF.

This guarantees 100% visual parity with Chromium's PNG/JPG rendering (same Skia
+ HarfBuzz shaping, true emboldened outlines for faux bold, italic, ligatures,
and font fallbacks) while preserving the original ``<g id="..." data-name="...">``
layer structure, non-text artwork, and whitespace elements.
"""

from __future__ import annotations

import base64
from copy import deepcopy
from functools import lru_cache
import math
import re
import struct
from typing import Any
from xml.etree import ElementTree as ET

import fitz


SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"

ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

IDENTITY_MATRIX = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
_TRANSFORM_TOKEN_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")
_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_INHERITED_STYLE_PROPS = (
    "fill",
    "fill-opacity",
    "fill-rule",
    "stroke",
    "stroke-width",
    "stroke-opacity",
    "stroke-linecap",
    "stroke-linejoin",
    "stroke-miterlimit",
    "opacity",
)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _normalize_family(value: str) -> str:
    first = str(value or "").split(",", 1)[0].strip()
    return first.strip("'\"").strip().casefold()


def _normalize_weight(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw or raw in {"normal", "400"}:
        return "normal"
    if raw in {"bold", "bolder"}:
        return "bold"
    try:
        return "bold" if float(raw) >= 600 else "normal"
    except ValueError:
        return raw


def _normalize_style(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in {"italic", "oblique"}:
        return "italic"
    return "normal"


def _parse_style_map(style_text: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in str(style_text or "").split(";"):
        part = item.strip()
        if not part or ":" not in part:
            continue
        key, val = part.split(":", 1)
        key = key.strip().lower()
        val = val.strip()
        if key:
            result[key] = val
    return result


def _serialize_style_map(style_map: dict[str, str]) -> str:
    return ";".join(
        f"{k}:{v}" for k, v in style_map.items() if str(v or "").strip() != ""
    )


def _element_style_value(element: ET.Element, prop: str) -> str:
    direct = element.attrib.get(prop)
    if direct is not None and str(direct).strip() != "":
        return str(direct).strip()
    return _parse_style_map(element.attrib.get("style")).get(prop.lower(), "")


def read_sfnt_style_flags(content: bytes) -> tuple[int, bool]:
    """Return (usWeightClass, is_italic) parsed from SFNT OS/2 and post tables."""
    if len(content) < 12 or content[:4] not in (b"\x00\x01\x00\x00", b"OTTO", b"true"):
        return 400, False
    num_tables = struct.unpack_from(">H", content, 4)[0]
    if num_tables > 4096 or 12 + num_tables * 16 > len(content):
        return 400, False
    weight_class = 400
    is_italic = False
    for i in range(num_tables):
        rec = 12 + i * 16
        tag = content[rec : rec + 4]
        offset, length = struct.unpack_from(">II", content, rec + 8)
        if offset + length > len(content):
            continue
        if tag == b"OS/2" and length >= 64:
            weight_class = struct.unpack_from(">H", content, offset + 4)[0] or 400
            fs_selection = struct.unpack_from(">H", content, offset + 62)[0]
            if fs_selection & 1:
                is_italic = True
        elif tag == b"post" and length >= 8:
            italic_angle = struct.unpack_from(">i", content, offset + 4)[0]
            if italic_angle != 0:
                is_italic = True
    return weight_class, is_italic


def _detect_preferred_category(family: str) -> str:
    lower = str(family or "").lower()
    if re.search(
        r"(sans|arial|helvetica|gothic|yahei|segoe|calibri|montserrat|lato|futura|avenir|century|gill|roboto|inter|poppins)",
        lower,
    ):
        return "sans"
    return "serif"


def _mat_mul(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _parse_svg_transform(transform_str: str | None) -> tuple[float, float, float, float, float, float]:
    mat = IDENTITY_MATRIX
    if not transform_str:
        return mat
    for fn, args_str in _TRANSFORM_TOKEN_RE.findall(transform_str):
        nums = [float(n) for n in _NUMBER_RE.findall(args_str)]
        fn_lower = fn.lower()
        step: tuple[float, float, float, float, float, float] | None = None
        if fn_lower == "matrix" and len(nums) >= 6:
            step = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif fn_lower == "translate" and len(nums) >= 1:
            tx = nums[0]
            ty = nums[1] if len(nums) >= 2 else 0.0
            step = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif fn_lower == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) >= 2 else sx
            step = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif fn_lower == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            cos_a = math.cos(rad)
            sin_a = math.sin(rad)
            rot = (cos_a, sin_a, -sin_a, cos_a, 0.0, 0.0)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                step = _mat_mul(_mat_mul((1, 0, 0, 1, cx, cy), rot), (1, 0, 0, 1, -cx, -cy))
            else:
                step = rot
        elif fn_lower == "skewx" and len(nums) >= 1:
            step = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif fn_lower == "skewy" and len(nums) >= 1:
            step = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        if step is not None:
            mat = _mat_mul(mat, step)
    return mat


def _format_num(value: float) -> str:
    if abs(value) < 1e-12:
        return "0"
    formatted = f"{value:.8f}".rstrip("0").rstrip(".")
    return "0" if formatted in {"-0", ""} else formatted


def _format_matrix(mat: tuple[float, float, float, float, float, float]) -> str:
    return f"matrix({' '.join(_format_num(v) for v in mat)})"


def _visible_chars(element: ET.Element) -> list[str]:
    text = "".join(element.itertext())
    return [
        ch
        for ch in text
        if ch not in {"\uFE0E", "\uFE0F"} and not ch.isspace()
    ]


def _has_visible_text(element: ET.Element) -> bool:
    for node in element.iter():
        if _local_name(node.tag) == "text" and _visible_chars(node):
            return True
    return False


def _has_non_text_drawable(element: ET.Element) -> bool:
    for node in element.iter():
        if node is element:
            continue
        name = _local_name(node.tag)
        if name in {"rect", "image", "path", "circle", "ellipse", "line", "polyline", "polygon"}:
            return True
    return False


def _has_whitespace_only_text(element: ET.Element) -> bool:
    for node in element.iter():
        if _local_name(node.tag) == "text" and not _visible_chars(node):
            return True
    return False


def _strip_non_text_leaves(element: ET.Element) -> None:
    """Keep only ancestor <g> wrappers and visible <text> elements inside clone."""
    to_remove = []
    for child in list(element):
        name = _local_name(child.tag)
        if name == "text":
            if not _visible_chars(child):
                to_remove.append(child)
        elif name == "g":
            _strip_non_text_leaves(child)
            if len(child) == 0:
                to_remove.append(child)
        else:
            to_remove.append(child)
    for child in to_remove:
        element.remove(child)


def _remove_visible_text_nodes(element: ET.Element) -> None:
    """Remove visible <text> elements from original layer, keeping non-text & spaces."""
    to_remove = []
    for child in list(element):
        name = _local_name(child.tag)
        if name == "text":
            if _visible_chars(child):
                to_remove.append(child)
        elif name == "g":
            _remove_visible_text_nodes(child)
            if len(child) == 0 and not child.attrib.get("id"):
                to_remove.append(child)
    for child in to_remove:
        element.remove(child)


def _css_escape_string(value: str) -> str:
    return (
        '"'
        + str(value or "")
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", "")
        + '"'
    )


def _extract_inlined_paths_from_mupdf_svg(
    mu_svg_text: str,
    target_width: float,
    target_height: float,
) -> list[ET.Element]:
    """Inline MuPDF <defs>/<use> glyph paths into standalone 96-DPI <path> nodes."""
    mu_root = ET.fromstring(mu_svg_text)
    pdf_w = float(mu_root.attrib.get("width") or 0)
    pdf_h = float(mu_root.attrib.get("height") or 0)
    if pdf_w <= 0 or pdf_h <= 0:
        vb = [float(n) for n in _NUMBER_RE.findall(mu_root.attrib.get("viewBox") or "")]
        if len(vb) == 4:
            pdf_w, pdf_h = vb[2], vb[3]
    scale_x = (target_width / pdf_w) if pdf_w > 0 else (96.0 / 72.0)
    scale_y = (target_height / pdf_h) if pdf_h > 0 else (96.0 / 72.0)
    root_scale = (scale_x, 0.0, 0.0, scale_y, 0.0, 0.0)

    defs_map: dict[str, ET.Element] = {}
    for el in mu_root.iter():
        if _local_name(el.tag) == "defs":
            for def_child in el:
                def_id = def_child.attrib.get("id")
                if def_id:
                    defs_map[def_id] = def_child

    out_paths: list[ET.Element] = []

    def merge_visual_attrs(parent_attrs: dict[str, str], el: ET.Element) -> dict[str, str]:
        merged = dict(parent_attrs)
        for prop in _INHERITED_STYLE_PROPS:
            val = el.attrib.get(prop)
            if val is not None and val != "":
                merged[prop] = val
        for prop, val in _parse_style_map(el.attrib.get("style")).items():
            if prop in _INHERITED_STYLE_PROPS and val != "":
                merged[prop] = val
        return merged

    def emit_path(
        d_value: str,
        matrix: tuple[float, float, float, float, float, float],
        visual: dict[str, str],
    ) -> None:
        d_clean = (d_value or "").strip()
        if not d_clean:
            return
        # Skip empty whitespace glyphs emitted by MuPDF as zero-area "M0 0Z".
        if re.fullmatch(r"M\s*0(?:\.0+)?\s+0(?:\.0+)?\s*Z?", d_clean, re.I):
            return
        style_map = dict(visual)
        if "fill" not in style_map:
            style_map["fill"] = "#000000"
        if style_map.get("fill", "").lower() == "none" and not style_map.get("stroke"):
            return
        # Scale stroke-width if an explicit stroke exists on the PDF path.
        if "stroke-width" in style_map:
            try:
                sw = float(style_map["stroke-width"])
                # Stroke is scaled by the path's own transform in SVG, so leave as-is.
                if not math.isfinite(sw) or sw <= 0:
                    style_map.pop("stroke-width", None)
            except ValueError:
                pass
        path_el = ET.Element(f"{{{SVG_NS}}}path")
        path_el.set("d", d_clean)
        path_el.set("transform", _format_matrix(matrix))
        style_str = _serialize_style_map(style_map)
        if style_str:
            path_el.set("style", style_str)
        out_paths.append(path_el)

    def walk(
        node: ET.Element,
        cur_mat: tuple[float, float, float, float, float, float],
        cur_visual: dict[str, str],
    ) -> None:
        name = _local_name(node.tag)
        if name == "defs":
            return
        node_mat = _mat_mul(cur_mat, _parse_svg_transform(node.attrib.get("transform")))
        node_visual = merge_visual_attrs(cur_visual, node)
        if name == "use":
            href = node.attrib.get(f"{{{XLINK_NS}}}href") or node.attrib.get("href") or ""
            ref_id = href.lstrip("#")
            ref_el = defs_map.get(ref_id)
            if ref_el is None:
                return
            ux = float(node.attrib.get("x") or 0)
            uy = float(node.attrib.get("y") or 0)
            use_mat = _mat_mul(node_mat, (1.0, 0.0, 0.0, 1.0, ux, uy)) if (ux or uy) else node_mat
            if _local_name(ref_el.tag) == "path":
                p_mat = _mat_mul(use_mat, _parse_svg_transform(ref_el.attrib.get("transform")))
                p_visual = merge_visual_attrs(node_visual, ref_el)
                emit_path(ref_el.attrib.get("d", ""), p_mat, p_visual)
            else:
                for sub in ref_el:
                    walk(sub, use_mat, node_visual)
            return
        if name == "path":
            emit_path(node.attrib.get("d", ""), node_mat, node_visual)
            return
        for child in node:
            walk(child, node_mat, node_visual)

    for top in mu_root:
        walk(top, root_scale, {})
    return out_paths


def _parse_svg_dimensions(root: ET.Element) -> tuple[float, float]:
    w_str = root.attrib.get("width") or ""
    h_str = root.attrib.get("height") or ""
    w_nums = _NUMBER_RE.findall(w_str)
    h_nums = _NUMBER_RE.findall(h_str)
    if w_nums and h_nums:
        return float(w_nums[0]), float(h_nums[0])
    vb = [float(n) for n in _NUMBER_RE.findall(root.attrib.get("viewBox") or "")]
    if len(vb) == 4:
        return vb[2], vb[3]
    raise RuntimeError("SVG 缺少有效宽高，无法执行矢量转曲")


def _build_fitz_font(font_bytes: bytes) -> fitz.Font:
    return fitz.Font(fontbuffer=font_bytes)


@lru_cache(maxsize=32)
def _cached_fitz_font(font_bytes: bytes) -> fitz.Font:
    return _build_fitz_font(font_bytes)


def _font_has_char(font: fitz.Font, ch: str) -> bool:
    if not ch or ch.isspace():
        return True
    try:
        return bool(font.has_glyph(ord(ch)))
    except Exception:
        return False


def convert_svg_text_to_paths(
    editable_svg: str,
    *,
    browser: Any,
    primary_fonts: list[dict[str, Any]],
    fallback_fonts: list[dict[str, Any]],
    captured_glyphs: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Convert all visible <text> elements in editable_svg into pure vector <path>s.

    Parameters
    ----------
    editable_svg:
        The CorelDRAW-compatible editable SVG string returned by Fabric.
    browser:
        The active Playwright Chromium Browser instance.
    primary_fonts:
        List of dicts with keys ``family``, ``weight``, ``style``, ``bytes``, ``mime``.
    fallback_fonts:
        Ordered list of dicts with keys ``family``, ``category``, ``bytes``, ``mime``.
    """
    xml_body = editable_svg.split("<!-- Creator: CorelDRAW -->", 1)[-1].strip()
    root = ET.fromstring(xml_body)
    width, height = _parse_svg_dimensions(root)

    # Index primary fonts by (family, weight, style) -> (family, weight) -> family
    by_exact: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_weight: dict[tuple[str, str], dict[str, Any]] = {}
    by_family: dict[str, dict[str, Any]] = {}
    for entry in primary_fonts:
        fam = _normalize_family(entry.get("family", ""))
        if not fam or not entry.get("bytes"):
            continue
        w = _normalize_weight(entry.get("weight"))
        s = _normalize_style(entry.get("style"))
        by_exact[(fam, w, s)] = entry
        by_weight.setdefault((fam, w), entry)
        by_family.setdefault(fam, entry)

    def resolve_primary(raw_family: str, raw_weight: str, raw_style: str) -> dict[str, Any] | None:
        fam = _normalize_family(raw_family)
        w = _normalize_weight(raw_weight)
        s = _normalize_style(raw_style)
        return by_exact.get((fam, w, s)) or by_weight.get((fam, w)) or by_family.get(fam)

    def ordered_fallbacks(preferred_category: str) -> list[tuple[int, dict[str, Any]]]:
        def rank(item: tuple[int, dict[str, Any]]) -> tuple[int, int]:
            idx, fb = item
            cat = str(fb.get("category") or "").lower()
            if cat == "priority" or not cat:
                return (0, idx)
            if cat == preferred_category:
                return (1, idx)
            if cat in {"serif", "sans"}:
                return (2, idx)
            return (3, idx)

        return sorted(enumerate(fallback_fonts), key=rank)

    captured_map: dict[str, dict[str, Any]] = {}
    for raw_key, entry in (captured_glyphs or {}).items():
        if not isinstance(entry, dict) or not str(entry.get("d") or "").strip():
            continue
        parts = str(raw_key).split("|")
        if len(parts) >= 4:
            norm_k = (
                f"{_normalize_family(parts[0])}|"
                f"{_normalize_weight(parts[1])}|"
                f"{_normalize_style(parts[2])}|"
                f"{'|'.join(parts[3:])}"
            )
        else:
            norm_k = str(raw_key)
        captured_map[norm_k] = entry

    def _resolve_captured_for_element(
        el: ET.Element,
        parent_text: ET.Element | None = None,
    ) -> dict[str, Any] | None:
        if not captured_map:
            return None
        explicit_key = el.attrib.get("data-captured-glyph-key")
        if explicit_key:
            parts = explicit_key.split("|")
            if len(parts) >= 4:
                norm_k = (
                    f"{_normalize_family(parts[0])}|"
                    f"{_normalize_weight(parts[1])}|"
                    f"{_normalize_style(parts[2])}|"
                    f"{'|'.join(parts[3:])}"
                )
                if norm_k in captured_map:
                    return captured_map[norm_k]
            if explicit_key in captured_map:
                return captured_map[explicit_key]
        text_val = el.text or ""
        if len(text_val) == 1 and not text_val.isspace() and len(list(el)) == 0:
            raw_fam = _element_style_value(el, "font-family") or (
                _element_style_value(parent_text, "font-family") if parent_text is not None else ""
            )
            raw_w = _element_style_value(el, "font-weight") or (
                _element_style_value(parent_text, "font-weight") if parent_text is not None else ""
            )
            raw_s = _element_style_value(el, "font-style") or (
                _element_style_value(parent_text, "font-style") if parent_text is not None else ""
            )
            norm_k = f"{_normalize_family(raw_fam)}|{_normalize_weight(raw_w)}|{_normalize_style(raw_s)}|{text_val}"
            return captured_map.get(norm_k)
        return None

    def _uncaptured_visible_chars(text_node: ET.Element) -> list[str]:
        if _resolve_captured_for_element(text_node) is not None:
            return []
        chars_out: list[str] = []
        if text_node.text:
            for ch in text_node.text:
                if not ch.isspace():
                    chars_out.append(ch)
        for sub in list(text_node):
            if _local_name(sub.tag) == "tspan" and _resolve_captured_for_element(sub, text_node) is not None:
                # Covered by operator's captured local-browser vector outline.
                if sub.tail:
                    for ch in sub.tail:
                        if not ch.isspace():
                            chars_out.append(ch)
                continue
            for ch in _visible_chars(sub):
                chars_out.append(ch)
            if sub.tail:
                for ch in sub.tail:
                    if not ch.isspace():
                        chars_out.append(ch)
        return chars_out

    # Step 1: Collect top-level layers that contain visible <text> & verify glyphs.
    text_layer_indices: list[int] = []
    used_fallback_indices: set[int] = set()
    layer_fallback_map: dict[int, list[int]] = {}
    blocking_errors: list[str] = []

    for idx, child in enumerate(list(root)):
        if not _has_visible_text(child):
            continue
        layer_label = child.attrib.get("data-name") or child.attrib.get("id") or f"图层#{idx}"
        layer_needed_fallbacks: list[int] = []

        for node in child.iter():
            if _local_name(node.tag) != "text":
                continue
            chars = _uncaptured_visible_chars(node)
            if not chars:
                continue
            raw_family = _element_style_value(node, "font-family")
            raw_weight = _element_style_value(node, "font-weight")
            raw_style = _element_style_value(node, "font-style")
            font_entry = resolve_primary(raw_family, raw_weight, raw_style)
            if font_entry is None:
                blocking_errors.append(
                    f"图层「{layer_label}」缺少字体文件配置（字体：{raw_family or '未指定'}），无法转曲"
                )
                continue
            try:
                fitz_font = _cached_fitz_font(font_entry["bytes"])
            except Exception as exc:
                blocking_errors.append(
                    f"图层「{layer_label}」字体「{font_entry.get('family')}」无法解析：{exc}"
                )
                continue
            preferred_cat = _detect_preferred_category(str(font_entry.get("family") or raw_family))
            missing: list[str] = []
            seen_missing: set[str] = set()
            for ch in chars:
                if _font_has_char(fitz_font, ch):
                    continue
                found_fb_idx: int | None = None
                for fb_idx, fb in ordered_fallbacks(preferred_cat):
                    fb_bytes = fb.get("bytes")
                    if not fb_bytes:
                        continue
                    try:
                        fb_font = _cached_fitz_font(fb_bytes)
                    except Exception:
                        continue
                    if _font_has_char(fb_font, ch):
                        found_fb_idx = fb_idx
                        break
                if found_fb_idx is not None:
                    used_fallback_indices.add(found_fb_idx)
                    if found_fb_idx not in layer_needed_fallbacks:
                        layer_needed_fallbacks.append(found_fb_idx)
                elif ch not in seen_missing:
                    seen_missing.add(ch)
                    missing.append(ch)
            if missing:
                display = "、".join(f"「{c}」(U+{ord(c):04X})" for c in missing)
                blocking_errors.append(
                    f"图层「{layer_label}」(字体 {font_entry.get('family')}) 存在无法转曲的缺失字符：{display}"
                )

        text_layer_indices.append(idx)
        layer_fallback_map[idx] = layer_needed_fallbacks

    if blocking_errors:
        unique_errors = list(dict.fromkeys(blocking_errors))
        raise RuntimeError("转曲失败，已拦截生成：" + "；".join(unique_errors))

    # Strip external @font-face style tag from curved output
    for child in list(root):
        if _local_name(child.tag) == "style" and child.attrib.get("id") == "external-font-resources":
            root.remove(child)
            # Re-index text_layer_indices because a sibling before them was removed
    # Recompute text_layer_indices cleanly against current root children
    text_layer_elements = [child for child in list(root) if _has_visible_text(child)]
    if not text_layer_elements:
        serialized = ET.tostring(root, encoding="unicode")
        return _wrap_corel_svg(serialized)

    # Step 2: Build @font-face CSS with safe internal aliases (__PrimaryFont_N)
    # so font family names containing dots/digits/punctuation (e.g. "Foo.ttf")
    # never fail CSS parsing on SVG <text font-family="..."> attributes.
    # Also use honest OS/2 weight/style so Chromium synthesizes faux bold/italic
    # identically to the PNG canvas!
    font_css_rules: list[str] = []
    primary_alias_by_key: dict[tuple[str, str, str], str] = {}
    primary_alias_by_weight: dict[tuple[str, str], str] = {}
    primary_alias_by_family: dict[str, str] = {}
    family_alias_map: dict[str, str] = {}
    seen_css_keys: set[tuple[str, str, str]] = set()
    next_primary_idx = 0
    for entry in primary_fonts:
        fam = str(entry.get("family") or "").strip()
        raw_bytes = entry.get("bytes")
        if not fam or not raw_bytes:
            continue
        fam_norm = _normalize_family(fam)
        alias = family_alias_map.get(fam_norm)
        if alias is None:
            alias = f"__VectorPrimary_{next_primary_idx}"
            next_primary_idx += 1
            family_alias_map[fam_norm] = alias
        req_weight = _normalize_weight(entry.get("weight"))
        req_style = _normalize_style(entry.get("style"))
        weight_class, is_italic = read_sfnt_style_flags(raw_bytes)
        eff_weight = "normal" if (req_weight == "bold" and weight_class < 600) else req_weight
        eff_style = "normal" if (req_style == "italic" and not is_italic) else req_style
        primary_alias_by_key[(fam_norm, req_weight, req_style)] = alias
        primary_alias_by_weight.setdefault((fam_norm, req_weight), alias)
        primary_alias_by_family.setdefault(fam_norm, alias)
        css_key = (alias, eff_weight, eff_style)
        if css_key in seen_css_keys:
            continue
        seen_css_keys.add(css_key)
        mime = str(entry.get("mime") or "font/ttf")
        b64 = base64.b64encode(raw_bytes).decode("ascii")
        font_css_rules.append(
            f'@font-face {{ font-family: "{alias}"; '
            f"font-style: {eff_style}; font-weight: {eff_weight}; font-display: block; "
            f'src: url("data:{mime};base64,{b64}"); }}'
        )

    fallback_family_names: dict[int, str] = {}
    for fb_idx in sorted(used_fallback_indices):
        fb = fallback_fonts[fb_idx]
        fb_bytes = fb.get("bytes")
        if not fb_bytes:
            continue
        alias = f"__VectorFallback_{fb_idx}"
        fallback_family_names[fb_idx] = alias
        mime = str(fb.get("mime") or "font/ttf")
        b64 = base64.b64encode(fb_bytes).decode("ascii")
        font_css_rules.append(
            f'@font-face {{ font-family: "{alias}"; font-style: normal; font-weight: normal; '
            f'font-display: block; src: url("data:{mime};base64,{b64}"); }}'
        )

    def _build_captured_path_element(
        source_el: ET.Element,
        parent_text: ET.Element,
        entry: dict[str, Any],
    ) -> ET.Element:
        text_transform = str(parent_text.attrib.get("transform") or "").strip()
        x_val = float(source_el.attrib.get("x") or parent_text.attrib.get("x") or 0.0)
        y_val = float(source_el.attrib.get("y") or parent_text.attrib.get("y") or 0.0)
        dy_val = float(source_el.attrib.get("dy") or 0.0)
        rot_raw = str(source_el.attrib.get("rotate") or parent_text.attrib.get("rotate") or "").strip()
        fs_raw = (
            _element_style_value(source_el, "font-size")
            or _element_style_value(parent_text, "font-size")
            or "16"
        )
        fs_nums = _NUMBER_RE.findall(fs_raw)
        font_size = float(fs_nums[0]) if fs_nums else 16.0
        units_per_em = float(entry.get("unitsPerEm") or 1000.0) or 1000.0
        scale = font_size / units_per_em
        transforms: list[str] = []
        if text_transform:
            transforms.append(text_transform)
        transforms.append(f"translate({_format_num(x_val)},{_format_num(y_val + dy_val)})")
        if rot_raw:
            rot_nums = _NUMBER_RE.findall(rot_raw)
            if rot_nums:
                transforms.append(f"rotate({_format_num(float(rot_nums[0]))})")
        transforms.append(f"scale({_format_num(scale)})")

        style_map: dict[str, str] = {}
        fill_val = (
            _element_style_value(source_el, "fill")
            or _element_style_value(parent_text, "fill")
            or "#000000"
        )
        style_map["fill"] = fill_val
        style_map["fill-rule"] = "nonzero"
        for prop in (
            "fill-opacity",
            "stroke",
            "stroke-opacity",
            "stroke-linecap",
            "stroke-linejoin",
            "stroke-miterlimit",
            "opacity",
        ):
            val = _element_style_value(source_el, prop) or _element_style_value(parent_text, prop)
            if val:
                style_map[prop] = val
        sw_raw = _element_style_value(source_el, "stroke-width") or _element_style_value(parent_text, "stroke-width")
        if sw_raw and style_map.get("stroke") not in {None, "", "none"}:
            sw_nums = _NUMBER_RE.findall(sw_raw)
            if sw_nums and scale > 0:
                style_map["stroke-width"] = _format_num(float(sw_nums[0]) / scale)

        return ET.Element(
            f"{{{SVG_NS}}}path",
            {
                "d": str(entry["d"]),
                "transform": " ".join(transforms),
                "style": _serialize_style_map(style_map),
            },
        )

    def _splice_captured_glyph_paths(container: ET.Element) -> None:
        if not captured_map:
            return
        parent_map = {child: parent for parent in container.iter() for child in parent}
        for tnode in [el for el in list(container.iter()) if _local_name(el.tag) == "text"]:
            parent = parent_map.get(tnode)
            if parent is None:
                continue
            direct_entry = _resolve_captured_for_element(tnode)
            if direct_entry is not None:
                path_el = _build_captured_path_element(tnode, tnode, direct_entry)
                siblings = list(parent)
                insert_pos = siblings.index(tnode)
                parent.remove(tnode)
                parent.insert(insert_pos, path_el)
                continue
            captured_paths: list[ET.Element] = []
            for sub in list(tnode):
                if _local_name(sub.tag) != "tspan":
                    continue
                entry = _resolve_captured_for_element(sub, tnode)
                if entry is None:
                    continue
                captured_paths.append(_build_captured_path_element(sub, tnode, entry))
                tnode.remove(sub)

            if captured_paths:
                siblings = list(parent)
                insert_pos = siblings.index(tnode) + 1
                for offset, path_el in enumerate(captured_paths):
                    parent.insert(insert_pos + offset, path_el)
                if not _visible_chars(tnode):
                    parent.remove(tnode)

    # Build one multi-page HTML document: 1 PDF page per text-bearing layer
    page_divs: list[str] = []
    fb_aliases_all = [fallback_family_names[i] for i in sorted(fallback_family_names)]
    for layer_el in text_layer_elements:
        clone = deepcopy(layer_el)
        if _local_name(clone.tag) == "g":
            _strip_non_text_leaves(clone)
        layer_svg = ET.Element(
            f"{{{SVG_NS}}}svg",
            {
                "width": _format_num(width),
                "height": _format_num(height),
                "viewBox": f"0 0 {_format_num(width)} {_format_num(height)}",
            },
        )
        layer_svg.append(clone)
        # Splice operator-captured glyph <path>s BEFORE rewriting font-family to
        # internal __VectorPrimary_N aliases so canonical family keys match!
        _splice_captured_glyph_paths(layer_svg)
        for tnode in layer_svg.iter():
            if _local_name(tnode.tag) != "text":
                continue
            raw_fam = _element_style_value(tnode, "font-family")
            raw_w = _element_style_value(tnode, "font-weight")
            raw_s = _element_style_value(tnode, "font-style")
            fam_norm = _normalize_family(raw_fam)
            w_norm = _normalize_weight(raw_w)
            s_norm = _normalize_style(raw_s)
            primary_alias = (
                primary_alias_by_key.get((fam_norm, w_norm, s_norm))
                or primary_alias_by_weight.get((fam_norm, w_norm))
                or primary_alias_by_family.get(fam_norm)
            )
            stack_parts: list[str] = []
            if primary_alias:
                stack_parts.append(f"'{primary_alias}'")
            elif raw_fam:
                stack_parts.append(f"'{raw_fam}'")
            stack_parts.extend(f"'{a}'" for a in fb_aliases_all)
            if stack_parts:
                new_ff = ", ".join(stack_parts)
                tnode.set("font-family", new_ff)
                smap = _parse_style_map(tnode.attrib.get("style"))
                if "font-family" in smap:
                    smap["font-family"] = new_ff
                    tnode.set("style", _serialize_style_map(smap))
        page_divs.append(f'<div class="layer-page">{ET.tostring(layer_svg, encoding="unicode")}</div>')

    w_str = _format_num(width)
    h_str = _format_num(height)
    html = (
        "<!doctype html><html><head><meta charset=\"utf-8\"><style>"
        f"@page {{ size: {w_str}px {h_str}px; margin: 0; }}"
        f"html, body {{ margin: 0; padding: 0; width: {w_str}px; background: transparent; }}"
        f".layer-page {{ width: {w_str}px; height: {h_str}px; overflow: hidden; "
        "page-break-after: always; break-after: page; }"
        ".layer-page:last-child { page-break-after: auto; break-after: auto; }"
        + "".join(font_css_rules)
        + "</style></head><body>"
        + "".join(page_divs)
        + "</body></html>"
    )

    # Step 3: Print ONE multi-page vector PDF in Chromium, extract paths per page via PyMuPDF
    pdf_page = browser.new_page(
        viewport={
            "width": max(1, int(math.ceil(width))),
            "height": max(1, int(math.ceil(height))),
        }
    )
    try:
        pdf_page.set_content(html, wait_until="load")
        pdf_page.evaluate("() => document.fonts.ready")
        pdf_bytes = pdf_page.pdf(
            width=f"{w_str}px",
            height=f"{h_str}px",
            margin={"top": "0", "right": "0", "bottom": "0", "left": "0"},
            print_background=False,
        )
    finally:
        pdf_page.close()

    pdf_doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        if len(pdf_doc) < len(text_layer_elements):
            raise RuntimeError(
                f"矢量 PDF 页数不足（预期 {len(text_layer_elements)}，实际 {len(pdf_doc)}）"
            )
        for page_index, layer_el in enumerate(text_layer_elements):
            mu_svg_text = pdf_doc[page_index].get_svg_image(text_as_path=True)
            inlined_paths = _extract_inlined_paths_from_mupdf_svg(
                mu_svg_text,
                target_width=width,
                target_height=height,
            )
            if not inlined_paths:
                layer_label = layer_el.attrib.get("data-name") or layer_el.attrib.get("id") or f"图层#{page_index}"
                raise RuntimeError(f"转曲失败，已拦截生成：图层「{layer_label}」未生成任何矢量路径")

            if _local_name(layer_el.tag) == "g":
                has_other = _has_non_text_drawable(layer_el) or _has_whitespace_only_text(layer_el)
                orig_transform = layer_el.attrib.pop("transform", None)
                if has_other:
                    _remove_visible_text_nodes(layer_el)
                    remaining = list(layer_el)
                    for rchild in remaining:
                        layer_el.remove(rchild)
                    if remaining:
                        wrapper = ET.Element(f"{{{SVG_NS}}}g")
                        if orig_transform:
                            wrapper.set("transform", orig_transform)
                        for rchild in remaining:
                            wrapper.append(rchild)
                        layer_el.append(wrapper)
                else:
                    for old_child in list(layer_el):
                        layer_el.remove(old_child)
                for p in inlined_paths:
                    layer_el.append(p)
            else:
                # Bare top-level <text>: replace with <g id=... data-name=...>
                wrapper = ET.Element(f"{{{SVG_NS}}}g")
                for keep_attr in ("id", "data-name"):
                    if keep_attr in layer_el.attrib:
                        wrapper.set(keep_attr, layer_el.attrib[keep_attr])
                for p in inlined_paths:
                    wrapper.append(p)
                parent_list = list(root)
                pos = parent_list.index(layer_el)
                root.remove(layer_el)
                root.insert(pos, wrapper)
    finally:
        pdf_doc.close()

    serialized = ET.tostring(root, encoding="unicode")
    output = _wrap_corel_svg(serialized)
    # Final XML sanity validation
    ET.fromstring(output.split("<!-- Creator: CorelDRAW -->", 1)[-1])
    return output


def _wrap_corel_svg(serialized_root: str) -> str:
    return "\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd">',
            "<!-- Creator: CorelDRAW -->",
            serialized_root,
        ]
    )

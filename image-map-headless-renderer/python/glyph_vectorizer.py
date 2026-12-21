"""Convert high-resolution anti-aliased glyph bitmaps into crisp SVG vector paths.

Used when an operator's browser renders a missing character with a local OS
fallback font: the browser captures a single cropped high-res glyph bitmap
(typically at 400px font size), and this module extracts sub-pixel contours via
Marching Squares (preserving outer contours and inner holes with consistent
winding) and fits corner-preserving straight lines + cubic Bezier curves.

The resulting SVG path ``d`` is normalized to ``unitsPerEm = 1000`` with origin
``(0, 0)`` on the character's left edge at the alphabetic baseline (``+x``
right, ``+y`` downward, matching Canvas 2D and SVG ``<text>`` coordinates).
"""

from __future__ import annotations

import base64
import io
import math
from typing import Iterable

import numpy as np
from PIL import Image


# Marching Squares segment table with foreground (>= threshold) always on the
# RIGHT of each directed segment (CW outer contours, CCW inner holes in +x/+y).
# Bitmask order: bit3=TL(v00), bit2=TR(v10), bit1=BR(v11), bit0=BL(v01).
_MS_TABLE: dict[int, tuple[tuple[str, str], ...]] = {
    0: (),
    1: (("L", "B"),),
    2: (("B", "R"),),
    3: (("L", "R"),),
    4: (("R", "T"),),
    # 5 (TR + BL) handled with saddle disambiguation
    6: (("B", "T"),),
    7: (("L", "T"),),
    8: (("T", "L"),),
    9: (("T", "B"),),
    # 10 (TL + BR) handled with saddle disambiguation
    11: (("T", "R"),),
    12: (("R", "L"),),
    13: (("R", "B"),),
    14: (("B", "L"),),
    15: (),
}


def decode_glyph_alpha_bitmap(png_data: bytes | str) -> np.ndarray:
    """Decode PNG bytes or data URL into a 2D float32 alpha array in [0, 255]."""
    if isinstance(png_data, str):
        raw_str = png_data.strip()
        if raw_str.startswith("data:") and "," in raw_str:
            raw_str = raw_str.split(",", 1)[1]
        raw_bytes = base64.b64decode(raw_str)
    else:
        raw_bytes = bytes(png_data)

    with Image.open(io.BytesIO(raw_bytes)) as img:
        if "A" in img.getbands():
            alpha = img.convert("RGBA").getchannel("A")
            arr = np.asarray(alpha, dtype=np.float32)
        else:
            # Fallback if grayscale/RGB without alpha: treat dark ink on white as alpha.
            gray = np.asarray(img.convert("L"), dtype=np.float32)
            arr = 255.0 - gray
    return arr


def _interp(v0: float, v1: float, level: float) -> float:
    denom = v1 - v0
    if abs(denom) < 1e-6:
        return 0.5
    t = (level - v0) / denom
    return 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)


def extract_subpixel_contours(
    alpha: np.ndarray,
    *,
    level: float = 127.5,
    min_area: float = 2.0,
) -> list[np.ndarray]:
    """Extract closed sub-pixel contours from a 2D alpha image using Marching Squares."""
    if alpha.ndim != 2 or alpha.size == 0:
        return []
    if float(alpha.max()) < level:
        return []

    pad = 2
    padded = np.pad(alpha.astype(np.float32, copy=False), pad, mode="constant", constant_values=0.0)
    v00 = padded[:-1, :-1]
    v10 = padded[:-1, 1:]
    v11 = padded[1:, 1:]
    v01 = padded[1:, :-1]

    case_grid = (
        ((v00 >= level).astype(np.uint8) << 3)
        | ((v10 >= level).astype(np.uint8) << 2)
        | ((v11 >= level).astype(np.uint8) << 1)
        | (v01 >= level).astype(np.uint8)
    )
    active_ys, active_xs = np.nonzero((case_grid != 0) & (case_grid != 15))
    if active_ys.size == 0:
        return []

    # Edge identifier -> outgoing list of (next_edge_key, start_xy, end_xy)
    # Using exact integer edge keys ('h', gx, gy) and ('v', gx, gy) prevents
    # floating-point stitching gaps between adjacent cells.
    outgoing: dict[tuple[str, int, int], list[tuple[tuple[str, int, int], tuple[float, float]]]] = {}

    def edge_info(cx: int, cy: int, side: str) -> tuple[tuple[str, int, int], tuple[float, float]]:
        # Pixel (x, y) covers [x, x+1] x [y, y+1], so its sample center is (x + 0.5, y + 0.5).
        if side == "T":
            t = _interp(float(v00[cy, cx]), float(v10[cy, cx]), level)
            return ("h", cx, cy), (cx + t - pad + 0.5, float(cy - pad) + 0.5)
        if side == "B":
            t = _interp(float(v01[cy, cx]), float(v11[cy, cx]), level)
            return ("h", cx, cy + 1), (cx + t - pad + 0.5, float(cy + 1 - pad) + 0.5)
        if side == "L":
            t = _interp(float(v00[cy, cx]), float(v01[cy, cx]), level)
            return ("v", cx, cy), (float(cx - pad) + 0.5, cy + t - pad + 0.5)
        # side == "R"
        t = _interp(float(v10[cy, cx]), float(v11[cy, cx]), level)
        return ("v", cx + 1, cy), (float(cx + 1 - pad) + 0.5, cy + t - pad + 0.5)

    for cy_np, cx_np in zip(active_ys, active_xs):
        cy = int(cy_np)
        cx = int(cx_np)
        c = int(case_grid[cy, cx])
        if c == 5:
            center = 0.25 * (
                float(v00[cy, cx]) + float(v10[cy, cx]) + float(v11[cy, cx]) + float(v01[cy, cx])
            )
            segs = (("L", "T"), ("R", "B")) if center >= level else (("L", "B"), ("R", "T"))
        elif c == 10:
            center = 0.25 * (
                float(v00[cy, cx]) + float(v10[cy, cx]) + float(v11[cy, cx]) + float(v01[cy, cx])
            )
            segs = (("T", "R"), ("B", "L")) if center >= level else (("T", "L"), ("B", "R"))
        else:
            segs = _MS_TABLE[c]
        for s_side, e_side in segs:
            s_key, s_pt = edge_info(cx, cy, s_side)
            e_key, _e_pt = edge_info(cx, cy, e_side)
            outgoing.setdefault(s_key, []).append((e_key, s_pt))

    contours: list[np.ndarray] = []
    while outgoing:
        start_key = next(iter(outgoing))
        pts: list[tuple[float, float]] = []
        curr_key = start_key
        while True:
            edges = outgoing.get(curr_key)
            if not edges:
                break
            next_key, pt = edges.pop()
            if not edges:
                del outgoing[curr_key]
            pts.append(pt)
            curr_key = next_key
            if curr_key == start_key:
                break
        if len(pts) < 3:
            continue
        arr = np.asarray(pts, dtype=np.float64)
        # Filter degenerate / micro noise loops by signed shoelace area
        x = arr[:, 0]
        y = arr[:, 1]
        area = 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))
        if area < min_area:
            continue
        contours.append(_dedupe_closed_loop(arr, min_dist=0.2))

    return contours


def _dedupe_closed_loop(pts: np.ndarray, *, min_dist: float = 0.2) -> np.ndarray:
    if len(pts) <= 3:
        return pts
    kept = [pts[0]]
    min_d2 = min_dist * min_dist
    for p in pts[1:]:
        d = p - kept[-1]
        if float(d[0] * d[0] + d[1] * d[1]) >= min_d2:
            kept.append(p)
    if len(kept) > 3:
        d = kept[-1] - kept[0]
        if float(d[0] * d[0] + d[1] * d[1]) < min_d2:
            kept.pop()
    return np.asarray(kept, dtype=np.float64)


def _walk_arc_offset(pts: np.ndarray, idx: int, target_dist: float, direction: int) -> np.ndarray:
    n = len(pts)
    acc = 0.0
    cur = idx
    steps = 0
    while acc < target_dist and steps < n // 2:
        nxt = (cur + direction) % n
        seg = pts[nxt] - pts[cur]
        seg_len = float(math.hypot(seg[0], seg[1]))
        if acc + seg_len >= target_dist and seg_len > 1e-9:
            rem = target_dist - acc
            return pts[cur] + seg * (rem / seg_len)
        acc += seg_len
        cur = nxt
        steps += 1
    return pts[cur]


def _detect_corners(
    pts: np.ndarray,
    *,
    window_px: float = 3.2,
    angle_threshold_deg: float = 38.0,
) -> list[int]:
    """Find sharp corner indices on a closed contour using arc-length chord tangents."""
    n = len(pts)
    if n < 6:
        return list(range(n))

    cos_thresh = math.cos(math.radians(angle_threshold_deg))
    turns = np.zeros(n, dtype=np.float64)
    for i in range(n):
        p_prev = _walk_arc_offset(pts, i, window_px, -1)
        p_next = _walk_arc_offset(pts, i, window_px, +1)
        v_in = pts[i] - p_prev
        v_out = p_next - pts[i]
        l_in = float(math.hypot(v_in[0], v_in[1]))
        l_out = float(math.hypot(v_out[0], v_out[1]))
        if l_in < 1e-6 or l_out < 1e-6:
            continue
        cos_a = float((v_in[0] * v_out[0] + v_in[1] * v_out[1]) / (l_in * l_out))
        cos_a = max(-1.0, min(1.0, cos_a))
        # Larger value means sharper corner (0 = straight, 2 = 180-deg hairpin)
        if cos_a < cos_thresh:
            turns[i] = 1.0 - cos_a

    # Non-maximum suppression within a small neighborhood along the loop
    nms_radius = max(2, min(6, n // 8))
    corners: list[int] = []
    for i in range(n):
        if turns[i] <= 0.0:
            continue
        is_peak = True
        for offset in range(-nms_radius, nms_radius + 1):
            if offset == 0:
                continue
            j = (i + offset) % n
            if turns[j] > turns[i] or (turns[j] == turns[i] and offset < 0):
                is_peak = False
                break
        if is_peak:
            corners.append(i)
    return corners


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(math.hypot(v[0], v[1]))
    if n < 1e-9:
        return np.array([1.0, 0.0], dtype=np.float64)
    return v / n


def _eval_cubic(b0: np.ndarray, b1: np.ndarray, b2: np.ndarray, b3: np.ndarray, u: np.ndarray) -> np.ndarray:
    om = 1.0 - u
    return (
        (om * om * om)[:, None] * b0
        + (3.0 * om * om * u)[:, None] * b1
        + (3.0 * om * u * u)[:, None] * b2
        + (u * u * u)[:, None] * b3
    )


def _eval_cubic_d1(b0: np.ndarray, b1: np.ndarray, b2: np.ndarray, b3: np.ndarray, u: np.ndarray) -> np.ndarray:
    om = 1.0 - u
    return (
        (3.0 * om * om)[:, None] * (b1 - b0)
        + (6.0 * om * u)[:, None] * (b2 - b1)
        + (3.0 * u * u)[:, None] * (b3 - b2)
    )


def _eval_cubic_d2(b0: np.ndarray, b1: np.ndarray, b2: np.ndarray, b3: np.ndarray, u: np.ndarray) -> np.ndarray:
    om = 1.0 - u
    return (6.0 * om)[:, None] * (b2 - 2.0 * b1 + b0) + (6.0 * u)[:, None] * (b3 - 2.0 * b2 + b1)


def _chord_length_params(pts: np.ndarray) -> np.ndarray:
    diffs = np.diff(pts, axis=0)
    dists = np.hypot(diffs[:, 0], diffs[:, 1])
    cum = np.concatenate(([0.0], np.cumsum(dists)))
    total = float(cum[-1])
    if total < 1e-9:
        return np.linspace(0.0, 1.0, len(pts))
    return cum / total


def _generate_bezier(
    pts: np.ndarray,
    u: np.ndarray,
    t_hat1: np.ndarray,
    t_hat2: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    b0 = pts[0]
    b3 = pts[-1]
    om = 1.0 - u
    b_1 = 3.0 * om * om * u
    b_2 = 3.0 * om * u * u
    a1 = b_1[:, None] * t_hat1[None, :]
    a2 = b_2[:, None] * t_hat2[None, :]

    c00 = float(np.sum(a1 * a1))
    c01 = float(np.sum(a1 * a2))
    c11 = float(np.sum(a2 * a2))

    b0_w = (om * om * om + b_1)[:, None] * b0[None, :]
    b3_w = (b_2 + u * u * u)[:, None] * b3[None, :]
    tmp = pts - (b0_w + b3_w)

    x0 = float(np.sum(a1 * tmp))
    x1 = float(np.sum(a2 * tmp))

    det_c = c00 * c11 - c01 * c01
    if abs(det_c) > 1e-9:
        alpha_l = (x0 * c11 - x1 * c01) / det_c
        alpha_r = (c00 * x1 - c01 * x0) / det_c
    else:
        alpha_l = 0.0
        alpha_r = 0.0

    seg_len = float(math.hypot(b3[0] - b0[0], b3[1] - b0[1]))
    eps = 1e-6 * max(seg_len, 1.0)
    if alpha_l < eps or alpha_r < eps or alpha_l > seg_len * 2.0 or alpha_r > seg_len * 2.0:
        alpha_l = alpha_r = seg_len / 3.0

    b1 = b0 + t_hat1 * alpha_l
    b2 = b3 + t_hat2 * alpha_r
    return b0, b1, b2, b3


def _reparameterize(
    pts: np.ndarray,
    u: np.ndarray,
    bez: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
) -> np.ndarray:
    b0, b1, b2, b3 = bez
    q = _eval_cubic(b0, b1, b2, b3, u)
    q1 = _eval_cubic_d1(b0, b1, b2, b3, u)
    q2 = _eval_cubic_d2(b0, b1, b2, b3, u)
    diff = q - pts
    num = np.sum(diff * q1, axis=1)
    den = np.sum(q1 * q1, axis=1) + np.sum(diff * q2, axis=1)
    u_new = u.copy()
    valid = np.abs(den) > 1e-9
    u_new[valid] = u[valid] - num[valid] / den[valid]
    u_new[0] = 0.0
    u_new[-1] = 1.0
    return np.clip(u_new, 0.0, 1.0)


def _max_line_error(pts: np.ndarray) -> float:
    if len(pts) <= 2:
        return 0.0
    p0 = pts[0]
    p1 = pts[-1]
    v = p1 - p0
    length = float(math.hypot(v[0], v[1]))
    rel = pts[1:-1] - p0
    if length < 1e-9:
        return float(np.max(np.hypot(rel[:, 0], rel[:, 1])))
    cross = np.abs(rel[:, 0] * v[1] - rel[:, 1] * v[0]) / length
    # Also ensure points stay within segment bounds (no fold-back)
    proj = (rel[:, 0] * v[0] + rel[:, 1] * v[1]) / (length * length)
    overshoot = np.maximum(0.0, np.maximum(-proj, proj - 1.0)) * length
    return float(np.max(np.hypot(cross, overshoot)))


def _endpoint_tangent(pts: np.ndarray, at_start: bool, lookahead_px: float = 3.0) -> np.ndarray:
    if len(pts) < 2:
        return np.array([1.0, 0.0], dtype=np.float64)
    if at_start:
        origin = pts[0]
        for i in range(1, len(pts)):
            v = pts[i] - origin
            if float(math.hypot(v[0], v[1])) >= lookahead_px:
                return _unit(v)
        return _unit(pts[-1] - origin)
    origin = pts[-1]
    for i in range(len(pts) - 2, -1, -1):
        v = pts[i] - origin
        if float(math.hypot(v[0], v[1])) >= lookahead_px:
            return _unit(v)
    return _unit(pts[0] - origin)


def _fit_segment(
    pts: np.ndarray,
    t_hat1: np.ndarray,
    t_hat2: np.ndarray,
    *,
    max_error: float = 0.45,
    line_error: float = 0.35,
    depth: int = 0,
) -> list[tuple[str, tuple[np.ndarray, ...]]]:
    """Fit straight line or recursive cubic Beziers to an open polyline."""
    if len(pts) <= 2 or _max_line_error(pts) <= line_error:
        return [("L", (pts[-1],))]

    u = _chord_length_params(pts)
    bez = _generate_bezier(pts, u, t_hat1, t_hat2)
    q = _eval_cubic(bez[0], bez[1], bez[2], bez[3], u)
    errs = np.sum((pts - q) ** 2, axis=1)
    split_idx = int(np.argmax(errs))
    max_err = math.sqrt(float(errs[split_idx]))

    if max_err <= max_error:
        return [("C", (bez[1], bez[2], bez[3]))]

    if max_err < max_error * 4.0:
        for _ in range(3):
            u = _reparameterize(pts, u, bez)
            bez = _generate_bezier(pts, u, t_hat1, t_hat2)
            q = _eval_cubic(bez[0], bez[1], bez[2], bez[3], u)
            errs = np.sum((pts - q) ** 2, axis=1)
            split_idx = int(np.argmax(errs))
            max_err = math.sqrt(float(errs[split_idx]))
            if max_err <= max_error:
                return [("C", (bez[1], bez[2], bez[3]))]

    if depth >= 10 or len(pts) <= 3:
        return [("C", (bez[1], bez[2], bez[3]))]

    split_idx = max(1, min(len(pts) - 2, split_idx))
    center_tan = _unit(pts[split_idx - 1] - pts[split_idx + 1])
    left = _fit_segment(
        pts[: split_idx + 1],
        t_hat1,
        center_tan,
        max_error=max_error,
        line_error=line_error,
        depth=depth + 1,
    )
    right = _fit_segment(
        pts[split_idx:],
        -center_tan,
        t_hat2,
        max_error=max_error,
        line_error=line_error,
        depth=depth + 1,
    )
    return left + right


def _contour_to_commands(
    contour: np.ndarray,
    *,
    max_error: float = 0.45,
    line_error: float = 0.35,
    corner_angle_deg: float = 38.0,
) -> list[tuple[str, tuple[np.ndarray, ...]]]:
    n = len(contour)
    if n < 3:
        return []

    corners = _detect_corners(contour, angle_threshold_deg=corner_angle_deg)
    if not corners:
        # Smooth oval (e.g. 'O' or dot): split at horizontal extrema for clean curves
        i_min = int(np.argmin(contour[:, 0]))
        i_max = int(np.argmax(contour[:, 0]))
        if i_min == i_max:
            i_max = (i_min + n // 2) % n
        split_indices = sorted({i_min, i_max})
        is_smooth_split = True
    else:
        split_indices = sorted(set(corners))
        is_smooth_split = False

    commands: list[tuple[str, tuple[np.ndarray, ...]]] = [
        ("M", (contour[split_indices[0]],))
    ]
    num_splits = len(split_indices)
    for k in range(num_splits):
        i0 = split_indices[k]
        i1 = split_indices[(k + 1) % num_splits]
        if i1 > i0:
            seg = contour[i0 : i1 + 1]
        else:
            seg = np.concatenate((contour[i0:], contour[: i1 + 1]), axis=0)
        if len(seg) < 2:
            continue
        if is_smooth_split:
            t1 = _unit(contour[(i0 + 1) % n] - contour[(i0 - 1) % n])
            t2 = -_unit(contour[(i1 + 1) % n] - contour[(i1 - 1) % n])
        else:
            t1 = _endpoint_tangent(seg, at_start=True)
            t2 = _endpoint_tangent(seg, at_start=False)
        commands.extend(
            _fit_segment(seg, t1, t2, max_error=max_error, line_error=line_error)
        )
    commands.append(("Z", ()))
    return commands


def _fmt_coord(value: float) -> str:
    if abs(value) < 0.05:
        return "0"
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def vectorize_glyph_bitmap(
    png_data: bytes | str,
    *,
    origin_x: float,
    baseline_y: float,
    capture_size: float,
    units_per_em: float = 1000.0,
    level: float = 127.5,
) -> str:
    """Trace an anti-aliased glyph bitmap into a normalized SVG path ``d`` string."""
    if capture_size <= 0:
        raise ValueError("capture_size 必须大于 0")
    alpha = decode_glyph_alpha_bitmap(png_data)
    contours = extract_subpixel_contours(alpha, level=level)
    if not contours:
        return ""

    scale = units_per_em / float(capture_size)
    # Keep fitting tolerance proportional to capture resolution (~0.001 em)
    max_error = max(0.35, min(0.8, capture_size / 800.0))
    line_error = max(0.25, min(0.6, capture_size / 1000.0))

    parts: list[str] = []
    for contour in contours:
        cmds = _contour_to_commands(
            contour,
            max_error=max_error,
            line_error=line_error,
        )
        for op, pts in cmds:
            if op == "Z":
                parts.append("Z")
            elif op in {"M", "L"}:
                p = pts[0]
                sx = (float(p[0]) - origin_x) * scale
                sy = (float(p[1]) - baseline_y) * scale
                parts.append(f"{op}{_fmt_coord(sx)} {_fmt_coord(sy)}")
            elif op == "C":
                coords: list[str] = []
                for p in pts:
                    sx = (float(p[0]) - origin_x) * scale
                    sy = (float(p[1]) - baseline_y) * scale
                    coords.append(f"{_fmt_coord(sx)} {_fmt_coord(sy)}")
                parts.append("C" + " ".join(coords))
    return "".join(parts)


def trace_glyph_batch(items: Iterable[dict]) -> list[dict]:
    """Batch-vectorize glyph capture payloads into compact SVG path descriptors."""
    results: list[dict] = []
    for item in items:
        key = str(item.get("key") or "")
        png_data = item.get("png_data_url") or item.get("pngDataUrl") or item.get("png_bytes")
        origin_x = float(item.get("origin_x", item.get("originX", 0.0)))
        baseline_y = float(item.get("baseline_y", item.get("baselineY", 0.0)))
        capture_size = float(item.get("capture_size", item.get("captureSize", 400.0)))
        advance = float(item.get("advance", 0.0))
        units_per_em = float(item.get("units_per_em", item.get("unitsPerEm", 1000.0)))
        if not png_data:
            raise ValueError(f"缺少字形位图数据：{key or '<unknown>'}")
        path_d = vectorize_glyph_bitmap(
            png_data,
            origin_x=origin_x,
            baseline_y=baseline_y,
            capture_size=capture_size,
            units_per_em=units_per_em,
        )
        results.append(
            {
                "key": key,
                "d": path_d,
                "advance": round(advance, 6),
                "unitsPerEm": int(round(units_per_em)),
            }
        )
    return results

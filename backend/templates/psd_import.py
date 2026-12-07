"""Read-only PSD to Fabric JSON conversion; never saves catalog records or assets."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
from threading import BoundedSemaphore
from uuid import NAMESPACE_URL, uuid5

MAX_PSD_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_LAYERS = 200
MAX_RESULT_BYTES = 64 * 1024 * 1024
MAX_ALLOC_BYTES = 512 * 1024 * 1024
IMPORT_TIMEOUT = 60
_IMPORT_SLOT = BoundedSemaphore(1)


class ImportBusyError(RuntimeError):
    pass


def validate_header(content: bytes):
    if len(content) < 26 or content[:4] != b"8BPS":
        raise ValueError("不是有效的 PSD 文件")
    version, reserved, channels, height, width, depth, mode = struct.unpack(
        ">H6sHIIHH", content[4:26]
    )
    if version != 1 or reserved != bytes(6):
        raise ValueError("只支持 PSD 文件，暂不支持 PSB")
    if not 1 <= channels <= 56 or depth not in (8, 16, 32) or mode not in (1, 3, 4):
        raise ValueError("只支持灰度、RGB 或 CMYK 的 8/16/32 位 PSD")
    if min(width, height) <= 0 or max(width, height) > 30000 or width * height > MAX_PIXELS:
        raise ValueError("PSD 画布最多支持 4000 万像素，单边不能超过 30000 像素")
    return width, height


def convert_psd(content: bytes, include_hidden: bool = False):
    if not _IMPORT_SLOT.acquire(blocking=False):
        raise ImportBusyError("已有 PSD 正在转换，请稍后重试")
    try:
        return _convert_psd(content, include_hidden)
    finally:
        _IMPORT_SLOT.release()


def _convert_psd(content: bytes, include_hidden: bool = False):
    """Isolate parsing from the API process and impose a wall-clock timeout."""
    validate_header(content)
    if len(content) > MAX_PSD_BYTES:
        raise ValueError("PSD 文件不能超过 32MB")
    with tempfile.TemporaryDirectory(prefix="psd-import-") as directory:
        source, result = Path(directory) / "source.psd", Path(directory) / "result.json"
        source.write_bytes(content)
        try:
            process = subprocess.run(
                [sys.executable, "-m", "backend.templates.psd_import", str(source),
                 str(result), "1" if include_hidden else "0"],
                cwd=Path(__file__).resolve().parents[2],
                capture_output=True, timeout=IMPORT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError("PSD 解析超过 60 秒，请简化文件后重试") from exc
        if process.returncode or not result.exists():
            raise ValueError("PSD 解析失败，文件可能损坏或包含暂不支持的结构")
        if result.stat().st_size > MAX_RESULT_BYTES:
            raise ValueError("PSD 转换结果超过 64MB，请减少图片图层或画布大小")
        data = json.loads(result.read_text(encoding="utf-8"))
        if "error" in data:
            raise ValueError(data["error"])
        return data


def _color(value):
    if not value or len(value) not in (2,4,5):
        return "#000000"
    values = [max(0, min(1, float(v))) for v in value]
    alpha = values[0]
    if len(values) == 5:
        cyan, magenta, yellow, black = values[1:]
        red, green, blue = [(1-channel)*(1-black) for channel in (cyan,magenta,yellow)]
    elif len(values) == 2:
        red = green = blue = values[1]
    else:
        red, green, blue = values[1:]
    return f"rgba({round(red*255)},{round(green*255)},{round(blue*255)},{alpha:.6g})"


def _text_style(style, scale):
    name = style.font_name
    return {
        "fontFamily": name, "fontSize": round(float(style.font_size) * scale, 6),
        "fill": _color(style.fill_color) if style.fill_flag else "transparent",
        # Photoshop's faux-bold flag is a synthetic preview instruction. Mapping it
        # to CSS bold makes script fonts visibly heavier than the PSD composite.
        # Keep real bold faces (their name carries Bold) while preserving the
        # original faux flag only as a warning below.
        "fontWeight": "bold" if "bold" in name.lower() else "normal",
        "fontStyle": "italic" if style.faux_italic or "italic" in name.lower() else "normal",
        "underline": style.underline, "linethrough": style.strikethrough,
        "charSpacing": style.tracking,
    }


def text_object(layer, common, ratio, warnings):
    paragraphs = list(layer.typesetting)
    runs = [run for paragraph in paragraphs for run in paragraph]
    if not runs:
        raise ValueError(f"文字图层“{layer.name}”缺少可解析的文字样式")
    if any(not run.style.font_name or run.style.font_size <= 0 for run in runs):
        raise ValueError(f"文字图层“{layer.name}”缺少有效字体名称或字号")
    a, b, c, d, _, _ = map(float, layer.transform)
    sx, sy = math.hypot(a, b), math.hypot(c, d)
    if min(sx, sy) <= 0:
        raise ValueError(f"文字图层“{layer.name}”存在无效变换")
    angle = math.degrees(math.atan2(b, a))
    left, top, right, bottom = layer.bbox
    cosine, sine = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
    bw, bh = right-left, bottom-top
    divisor = cosine*cosine-sine*sine
    if abs(divisor) > 0.05:
        width = abs((bw*cosine-bh*sine)/divisor)
        height = abs((bh*cosine-bw*sine)/divisor)
    else:
        width, height = bw, bh
    first = runs[0].style
    obj = {**common, **_text_style(first, sy*ratio), "type": "IText",
           "text": layer.text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\x00"),
           "left": (left+right)/2*ratio, "top": (top+bottom)/2*ratio,
           "width": max(1, width*ratio/(sx/sy)), "height": max(1, height*ratio),
           "scaleX": sx/sy, "angle": angle, "flipY": a*d-b*c < 0,
           "textAlign": {0:"left",1:"right",2:"center"}.get(int(paragraphs[0].style.justification), "justify"),
           "lineHeight": (first.leading/first.font_size if not first.auto_leading and first.leading > 0
                          else paragraphs[0].style.auto_leading), "styles": {}}
    # Fabric's character style map retains mixed fonts/sizes/colours.
    line, column = 0, 0
    for run in runs:
        style = _text_style(run.style, sy*ratio)
        for character in run.text.replace("\r\n", "\n").replace("\r", "\n"):
            if character == "\n":
                line, column = line+1, 0
            elif character != "\x00":
                obj["styles"].setdefault(str(line), {})[str(column)] = style.copy()
                column += 1
    warnings.append({"code":"TEXT_METRICS_APPROXIMATED", "layer_id":common["id"],
                     "message":"文字保留可编辑；Photoshop 与浏览器的字体度量不同，请核对换行、行距和位置。"})
    if any(run.style.stroke_flag or run.style.baseline_shift for run in runs):
        warnings.append({"code":"TEXT_STYLE_UNSUPPORTED", "layer_id":common["id"],
                         "message":"文字描边或基线偏移尚未转换，请在编辑器中补充。"})
    if any(run.style.faux_bold and "bold" not in run.style.font_name.lower() for run in runs):
        warnings.append({"code":"TEXT_FAUX_BOLD_NOT_APPLIED", "layer_id":common["id"],
                         "message":"PSD 使用了仿粗体标记；为避免浏览器渲染明显变粗，已按原字体常规字重导入。"})
    if abs(a*c+b*d) > sx*sy*0.001 or first.horizontal_scale != 1 or first.vertical_scale != 1:
        warnings.append({"code":"TEXT_TRANSFORM_APPROXIMATED", "layer_id":common["id"],
                         "message":"文字包含倾斜或字符缩放，需在编辑器中核对。"})
    return obj


def parse_psd(path: Path, include_hidden=False):
    from psd_tools import PSDImage, ParseLimits
    from psd_tools.constants import ColorMode, Resource

    content = path.read_bytes()
    validate_header(content)
    psd = PSDImage.open(io.BytesIO(content), max_alloc_bytes=MAX_ALLOC_BYTES,
                        parse_limits=ParseLimits(max_read_bytes=MAX_PSD_BYTES,
                                                 max_total_bytes=MAX_RESULT_BYTES,
                                                 max_objects=200000,max_nesting_depth=32))
    if sum(1 for _ in psd.descendants()) > MAX_LAYERS:
        raise ValueError("PSD 最多支持 200 个图层（包含分组及隐藏图层）")
    if sum(len(layer.text) for layer in psd.descendants() if layer.kind == "type") > 20000:
        raise ValueError("PSD 文字总长度不能超过 20000 字符")
    resolution = psd.image_resources.get_data(Resource.RESOLUTION_INFO)
    x_dpi = float(resolution.horizontal)/65536 if resolution else 72.0
    y_dpi = float(resolution.vertical)/65536 if resolution else 72.0
    if resolution and resolution.horizontal_unit == 2:
        x_dpi *= 2.54
    if resolution and resolution.vertical_unit == 2:
        y_dpi *= 2.54
    if not all(math.isfinite(v) and 1 <= v <= 9600 for v in (x_dpi,y_dpi)):
        raise ValueError("PSD 分辨率无效")
    if abs(x_dpi-y_dpi) > 0.01:
        raise ValueError("暂不支持横向与纵向分辨率不同的 PSD")
    ratio = 96/x_dpi
    width, height = psd.width*ratio, psd.height*ratio
    warnings, objects = [], []
    if resolution is None:
        warnings.append({"code":"DPI_ASSUMED", "message":"文件未保存分辨率，按 PSD 的 72 DPI 约定换算。"})
    if ColorMode(psd.color_mode).name == "CMYK":
        warnings.append({"code":"COLOR_CONVERTED", "message":"CMYK 转为浏览器 RGB 颜色，文字颜色近似换算；不能作为印刷色彩校样。"})
    skipped, text_count, image_count, output_bytes = 0, 0, 0, 0
    digest = hashlib.sha256(content).hexdigest()
    workarea = {"id":"workarea", "type":"Rect", "name":"PSD 工作区", "left":0,"top":0,
                "originX":"left","originY":"top", "width":width,"height":height,
                "workareaWidth":width,"workareaHeight":height,"scaleX":1,"scaleY":1,
                "layout":"fixed","fill":"#ffffff","selectable":False,"evented":False}
    objects.append(workarea)

    def walk(parent, trail=(), parent_visible=True):
        nonlocal skipped, text_count, image_count, output_bytes
        for index, layer in enumerate(parent):
            route = trail+(index,)
            visible = parent_visible and bool(layer.visible)
            if not visible and not include_hidden:
                skipped += 1
                continue
            if layer.is_group() and not layer.has_mask() and not layer.has_effects() and layer.opacity == 255:
                if layer.blend_mode.name not in ("NORMAL","PASS_THROUGH"):
                    warnings.append({"code":"BLEND_MODE", "message":f"分组“{layer.name}”的混合效果可能不同。"})
                walk(layer, route, visible)
                continue
            if layer.width <= 0 or layer.height <= 0:
                skipped += 1
                continue
            if layer.width*layer.height > MAX_PIXELS:
                raise ValueError("PSD 中存在超过 4000 万像素的图层")
            layer_id = str(uuid5(NAMESPACE_URL,f"psd:{digest}:{route}:{layer.layer_id}"))
            common = {"id":layer_id,"name":layer.name,"psdLayerId":layer.layer_id,
                      "originX":"center","originY":"center","scaleX":1,"scaleY":1,
                      "angle":0,"visible":visible,"opacity":layer.opacity/255}
            if layer.kind == "type" and not layer.has_mask() and not layer.has_effects():
                objects.append(text_object(layer,common,ratio,warnings))
                text_count += 1
            else:
                if layer.is_group() or layer.has_mask() or layer.has_effects():
                    picture = layer.composite(layer_filter=lambda item: include_hidden or item.is_visible())
                    common["opacity"] = 1  # Layer composite already applies opacity.
                else:
                    picture = layer.topil()
                if picture is None:
                    raise ValueError(f"图层“{layer.name}”无法提取图片，请在 Photoshop 中栅格化后重试")
                picture = picture.convert("RGBA")
                stream = io.BytesIO()
                picture.save(stream,format="PNG")
                encoded = base64.b64encode(stream.getvalue()).decode("ascii")
                output_bytes += len(encoded)
                if output_bytes > MAX_RESULT_BYTES//2:
                    raise ValueError("图片图层转换结果过大，请简化 PSD")
                left,top,right,bottom = layer.bbox
                objects.append({**common,"type":"Image","left":(left+right)/2*ratio,
                                "top":(top+bottom)/2*ratio,"width":picture.width,"height":picture.height,
                                "scaleX":(right-left)*ratio/picture.width,
                                "scaleY":(bottom-top)*ratio/picture.height,
                                "src":"data:image/png;base64,"+encoded})
                image_count += 1
                if layer.kind != "pixel" or layer.has_mask() or layer.has_effects():
                    warnings.append({"code":"RASTERIZED_LAYER","layer_id":layer_id,
                                     "message":f"“{layer.name}”已转为图片，复杂效果需预览核对。"})
            if layer.blend_mode.name not in ("NORMAL","PASS_THROUGH") or layer.clipping:
                warnings.append({"code":"BLEND_MODE","layer_id":layer_id,
                                 "message":"混合模式或剪贴效果未转换为可编辑效果，请核对视觉结果。"})

    walk(psd)
    return {"layers":{"objects":objects,"animations":[],"styles":[],"dataSources":[]},
            "canvas":{"width":width,"height":height,"unit":"px","dpi":96},
            "source":{"width":psd.width,"height":psd.height,"dpi":x_dpi,
                      "color_mode":ColorMode(psd.color_mode).name,"depth":psd.depth},
            "summary":{"text_layers":text_count,"image_layers":image_count,"skipped_layers":skipped},
            "warnings":warnings}


def convert_svg(content: bytes):
    from backend.templates.svg_import import convert_svg as convert
    if not _IMPORT_SLOT.acquire(blocking=False):
        raise ImportBusyError("已有 PSD/SVG 正在转换，请稍后重试")
    try:
        return convert(content)
    finally:
        _IMPORT_SLOT.release()


def match_fonts(data, fonts):
    def key(name):
        return re.sub(r"[^a-z0-9]", "", re.sub(r"\.(ttf|otf|woff2?|ttc)$", "", str(name or "").lower()))
    aliases = {}
    for font in fonts:
        if not font.get("enabled",True):
            continue
        for field in ("post_script_name","font_name","font_en","font_family","font_preferred"):
            alias = key(font.get(field))
            if alias:
                aliases.setdefault(alias,[]).append(font)
    missing, resolved = set(), {}
    def apply(style):
        requested = style.get("fontFamily","")
        candidates = aliases.get(key(requested),[])
        font = next((item for item in candidates if str(item.get("file_path","")).startswith(("http://","https://"))),None)
        if font:
            style.update(fontFamily=font.get("font_family") or requested,fontUrl=font["file_path"])
            resolved[(style["fontFamily"],style["fontUrl"])] = {
                "fontFamily":style["fontFamily"],"fontUrl":style["fontUrl"]}
        elif requested:
            missing.add(requested)
    for obj in data["layers"]["objects"]:
        if obj["type"] != "IText":
            continue
        apply(obj)
        for line in obj.get("styles",{}).values():
            for style in line.values():
                apply(style)
    for name in sorted(missing):
        data["warnings"].append({"code":"FONT_NOT_RESOLVED","font":name,
                                "message":"未匹配到可用字体 URL，请前端选择字体，禁止静默替换字体后保存。"})
    data["fonts"] = list(resolved.values())
    return data


if __name__ == "__main__":
    try:
        answer = parse_psd(Path(sys.argv[1]),sys.argv[3] == "1")
        encoded = json.dumps(answer,ensure_ascii=False,allow_nan=False)
        if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
            raise ValueError("PSD 转换结果超过 64MB")
    except Exception as exc:
        answer = {"error":str(exc) if isinstance(exc,ValueError) else "PSD 结构或图层暂不支持解析"}
        encoded = json.dumps(answer,ensure_ascii=False)
    Path(sys.argv[2]).write_text(encoded,encoding="utf-8")

"""SVG import using the same Fabric version as the editor, isolated from the API."""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from uuid import NAMESPACE_URL, uuid5

from backend.templates.psd_import import (
    IMPORT_TIMEOUT, MAX_LAYERS, MAX_PIXELS, MAX_PSD_BYTES, MAX_RESULT_BYTES,
)


def _length(value, fallback):
    if value is None or str(value).endswith('%'):
        return fallback
    match = re.fullmatch(r'\s*([+\-]?(?:\d*\.?\d+)(?:e[+\-]?\d+)?)\s*(px|mm|cm|in|pt|pc)?\s*',
                         value, re.I)
    if not match:
        raise ValueError('SVG 画布宽高必须使用 px/mm/cm/in/pt/pc 或 viewBox')
    return float(match[1]) * {'px': 1, 'mm': 96/25.4, 'cm': 96/2.54,
                             'in': 96, 'pt': 96/72, 'pc': 16}[str(match[2] or 'px').lower()]


def prepare_svg(content):
    """Bound structure/resources before passing uploaded XML to Fabric."""
    if not content or len(content) > MAX_PSD_BYTES:
        raise ValueError('SVG 文件不能为空，且不能超过 32MB')
    if b'<!ENTITY' in content.replace(b'\0', b'').upper():
        raise ValueError('SVG 不支持 XML 实体声明')
    try:
        root = ET.fromstring(content)
    except ET.ParseError as exc:
        raise ValueError('SVG 文件格式无效') from exc
    tag = lambda node: node.tag.rsplit('}', 1)[-1].lower()
    if tag(root) != 'svg':
        raise ValueError('不是有效的 SVG 文件')
    try:
        box = [float(v) for v in re.split(r'[\s,]+', root.get('viewBox', '').strip()) if v]
    except ValueError as exc:
        raise ValueError('SVG viewBox 无效') from exc
    if box and (len(box) != 4 or not all(map(math.isfinite, box)) or min(box[2:]) <= 0):
        raise ValueError('SVG viewBox 无效')
    width = _length(root.get('width'), box[2] if box else 0)
    height = _length(root.get('height'), box[3] if box else 0)
    if (not all(map(math.isfinite, (width, height))) or min(width, height) <= 0
            or max(width, height) > 30000 or width * height > MAX_PIXELS):
        raise ValueError('SVG 缺少有效画布尺寸，或超过 4000 万像素/单边 30000 像素限制')
    root.set('width', str(width))
    root.set('height', str(height))
    warnings, skipped, node_count, layer_count, text_count = [], 0, 0, 0, 0
    reported = set()
    shapes = {'rect', 'text', 'path', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'image'}
    containers = {'svg', 'g', 'defs', 'style', 'title', 'desc', 'metadata', 'tspan',
                  'clippath', 'lineargradient', 'radialgradient', 'stop'}

    def warn(code, message, element=''):
        key = (code, element)
        if key not in reported:
            reported.add(key)
            warnings.append({'code': code, 'message': message, 'element': element})

    def clean_css(value):
        value = re.sub(r'@font-face\s*\{[^}]*\}', '', value, flags=re.I)
        value = re.sub(r'@import[^;]*;', '', value, flags=re.I)
        def url(match):
            if match[1].strip(' \t\r\n\'"').startswith('#'):
                return match[0]
            warn('EXTERNAL_RESOURCE_SKIPPED', 'SVG 外部资源不会下载，请使用内嵌图片及字体库字体。')
            return 'none'
        return re.sub(r'url\(\s*([^)]*)\)', url, value, flags=re.I)

    def walk(parent, depth=0, in_defs=False):
        nonlocal skipped, node_count, layer_count, text_count
        if depth > 32:
            raise ValueError('SVG 分组层级不能超过 32')
        for child in list(parent):
            node_count += 1
            if node_count > 20000:
                raise ValueError('SVG 结构节点不能超过 20000')
            name = tag(child)
            # Embedded SVG font outlines are definitions, never visible layers.
            if name in {'font', 'font-face', 'glyph', 'missing-glyph'}:
                parent.remove(child)
                continue
            if name not in shapes | containers:
                parent.remove(child)
                if not in_defs:
                    skipped += 1
                    warn('SVG_ELEMENT_SKIPPED', f'暂不支持 SVG 元素 {name}，已跳过。', name)
                continue
            for attr, value in list(child.attrib.items()):
                local = attr.rsplit('}', 1)[-1].lower()
                if local.startswith('on'):
                    del child.attrib[attr]
                elif local == 'href' and not value.startswith('#'):
                    if name != 'image' or not re.match(r'data:image/(png|jpeg|jpg|webp|gif);base64,', value, re.I):
                        child.attrib.pop(attr, None)
                        if name == 'image':
                            parent.remove(child)
                            skipped += 1
                            warn('EXTERNAL_IMAGE_SKIPPED', '仅支持内嵌 PNG/JPEG/WebP/GIF 图片，外部图片未导入。')
                            break
                else:
                    child.set(attr, clean_css(value))
            else:
                if name == 'style':
                    child.text = clean_css(child.text or '')
                if not in_defs and name in shapes:
                    layer_count += 1
                    if layer_count > MAX_LAYERS:
                        raise ValueError('SVG 最多支持 200 个图层')
                    if name == 'text':
                        text_count += len(''.join(child.itertext()))
                        if text_count > 20000:
                            raise ValueError('SVG 文字总长度不能超过 20000 字符')
                        if any(tag(node) == 'tspan' for node in child.iter()):
                            warn('SVG_TEXT_SPANS', 'SVG 分段文字的独立样式及定位可能不同，请核对导入结果。')
                walk(child, depth + 1, in_defs or name == 'defs')

    # Root attributes can also contain event handlers or external URLs.
    for attr, value in list(root.attrib.items()):
        if attr.lower().startswith('on'):
            del root.attrib[attr]
        else:
            root.set(attr, clean_css(value))
    walk(root)
    ET.register_namespace('', 'http://www.w3.org/2000/svg')
    ET.register_namespace('xlink', 'http://www.w3.org/1999/xlink')
    return ET.tostring(root, encoding='unicode'), width, height, warnings, skipped


def convert_svg(content):
    svg, width, height, warnings, skipped = prepare_svg(content)
    with tempfile.TemporaryDirectory(prefix='svg-import-') as directory:
        source, target = Path(directory)/'source.svg', Path(directory)/'result.json'
        source.write_text(svg, encoding='utf-8')
        try:
            process = subprocess.run(
                [sys.executable, '-m', 'backend.templates.svg_import', str(source), str(target)],
                cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=IMPORT_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError('SVG 解析超过 60 秒，请简化文件后重试') from exc
        if process.returncode or not target.exists():
            raise ValueError('SVG 解析失败，请检查 Chromium 渲染环境及文件内容')
        if target.stat().st_size > MAX_RESULT_BYTES:
            raise ValueError('SVG 转换结果超过 64MB')
        result = json.loads(target.read_text(encoding='utf-8'))
        if 'error' in result:
            raise ValueError(result['error'])
    objects = result['objects']
    digest = hashlib.sha256(content).hexdigest()
    for index, obj in enumerate(objects):
        obj['id'] = str(uuid5(NAMESPACE_URL, f'svg:{digest}:{index}'))
    workarea = {'id': 'workarea', 'type': 'Rect', 'name': 'SVG 工作区',
                'left': 0, 'top': 0, 'originX': 'left', 'originY': 'top',
                'width': width, 'height': height, 'workareaWidth': width, 'workareaHeight': height,
                'scaleX': 1, 'scaleY': 1, 'layout': 'fixed', 'fill': '#ffffff',
                'selectable': False, 'evented': False}
    return {'layers': {'objects': [workarea, *objects], 'animations': [], 'styles': [], 'dataSources': []},
            'canvas': {'width': width, 'height': height, 'unit': 'px', 'dpi': 96},
            'source': {'width': width, 'height': height, 'format': 'svg'},
            'summary': {'text_layers': sum(o['type'] == 'IText' for o in objects),
                        'image_layers': sum(o['type'] == 'Image' for o in objects),
                        'path_layers': sum(o['type'] == 'Path' for o in objects),
                        'skipped_layers': skipped + result['skipped']},
            'warnings': warnings}


def parse_svg(path):
    from playwright.sync_api import sync_playwright
    from backend.templates.image_map_renderer import _load_runtime

    renderer = Path(__file__).resolve().parents[2]/'image-map-headless-renderer'
    runtime = _load_runtime(renderer/'python'/'render.py')
    with sync_playwright() as playwright:
        browser = runtime.launch_browser(
            playwright, browser_executable=os.getenv('IMAGE_MAP_RENDERER_BROWSER', ''),
            no_sandbox=os.getenv('IMAGE_MAP_RENDERER_NO_SANDBOX', '').lower() in {'1', 'true', 'yes'},
        )
        try:
            page = browser.new_page()
            page.route('**/*', lambda route: route.abort())
            page.add_script_tag(path=str(renderer/'vendor'/'fabric-7.4.0.min.js'))
            return page.evaluate('''async svg => {
                fabric.config.NUM_FRACTION_DIGITS = 12;
                const parsed = await fabric.loadSVGFromString(svg);
                let skipped = 0;
                const objects = parsed.objects.filter(object => {
                    if (!object || !object.visible) { skipped++; return false; }
                    return true;
                }).map(object => {
                    if (object.type === 'text') {
                        // Absorb viewBox scale into the font size, keeping the
                        // top-left fixed. Loading the catalog font in the editor
                        // may change the measured width, but must not move the
                        // start of a left-anchored text layer.
                        const anchor = object.getPointByOrigin('left', 'top');
                        const scale = object.scaleY;
                        object.set({fontSize: object.fontSize * scale,
                                    strokeWidth: object.strokeWidth * scale,
                                    scaleX: object.scaleX / scale, scaleY: 1,
                                    originX: 'left', originY: 'top'});
                        object.setPositionByOrigin(anchor, 'left', 'top');
                    }
                    const data = object.toObject();
                    if (data.type === 'Text') { data.type = 'IText'; data.styles = {}; }
                    if (data.fontFamily && !data.fontFamily.includes(',')) {
                        data.fontFamily = data.fontFamily.replace(/^['"]|['"]$/g, '');
                    }
                    data.name = object.id || (data.type === 'IText' ? data.text : data.type);
                    return data;
                });
                if (objects.length > 200) throw new Error('SVG 最多支持 200 个图层');
                return {objects, skipped};
            }''', path.read_text(encoding='utf-8'))
        finally:
            browser.close()


if __name__ == '__main__':
    try:
        result = parse_svg(Path(sys.argv[1]))
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        if len(encoded.encode('utf-8')) > MAX_RESULT_BYTES:
            raise ValueError('SVG 转换结果超过 64MB')
    except Exception as exc:
        encoded = json.dumps({'error': f'SVG 解析失败：{exc}'}, ensure_ascii=False)
    Path(sys.argv[2]).write_text(encoded, encoding='utf-8')

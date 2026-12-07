"""Read-only SVG import check against the actual frontend object factories.

Run with --svg FILE --frontend-root DIR --output-dir DIR. No API or database.
"""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.templates.psd_import import convert_svg
from backend.templates.image_map_renderer import _load_runtime
from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--svg', required=True, type=Path)
    parser.add_argument('--frontend-root', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    args = parser.parse_args()
    content = args.svg.read_bytes()
    result = convert_svg(content)
    build = subprocess.run(['node', '--input-type=module', '-e', '''
        import {build} from 'esbuild';
        const result = await build({stdin:{contents:`
            import factories from './src/image-map-editor/canvas/CanvasObject';
            import {resolveFabricObjectType} from './src/image-map-editor/canvas/handlers/resolveFabricObjectType';
            import * as fabric from 'fabric';
            globalThis.svgImportCheck = {factories, resolveFabricObjectType, fabric};
        `, resolveDir:process.cwd()}, bundle:true, write:false, format:'iife', platform:'browser',
          loader:{'.css':'empty', '.svg':'dataurl'}});
        process.stdout.write(result.outputFiles[0].text);
    '''], cwd=args.frontend_root, capture_output=True)
    if build.returncode:
        raise RuntimeError(build.stderr.decode('utf-8', errors='replace'))
    bundle = build.stdout.decode('utf-8')
    args.output_dir.mkdir(parents=True, exist_ok=True)
    runtime = _load_runtime(ROOT/'image-map-headless-renderer/python/render.py')
    with sync_playwright() as playwright:
        browser = runtime.launch_browser(playwright)
        try:
            page = browser.new_page(viewport={'width': 1200, 'height': 800}, device_scale_factor=1)
            page.set_content('<canvas id="canvas"></canvas>')
            page.add_script_tag(content=bundle)
            check = page.evaluate('''async result => {
                const {factories, resolveFabricObjectType, fabric} = svgImportCheck;
                const canvas = new fabric.StaticCanvas(document.getElementById('canvas'), {
                    width: Math.ceil(result.canvas.width), height: Math.ceil(result.canvas.height),
                    backgroundColor: '#fff', enableRetinaScaling:false,
                });
                for (const object of result.layers.objects.slice(1)) {
                    const type = resolveFabricObjectType(factories, object);
                    if (!type) throw new Error(`Unsupported canvas object type: ${object.type}`);
                    const restored = await fabric.util.enlivenObjectEnlivables(object);
                    const {type: ignored, ...options} = restored;
                    canvas.add(factories[type].create(options));
                }
                const before = canvas.toDataURL();
                const json = canvas.toJSON();
                canvas.clear();
                canvas.backgroundColor = '#fff';
                // Use the editor factories again, as opening a saved template does.
                for (const object of json.objects) {
                    const type = resolveFabricObjectType(factories, object);
                    const {type: ignored, ...options} = await fabric.util.enlivenObjectEnlivables(object);
                    canvas.add(factories[type].create(options));
                }
                if (before !== canvas.toDataURL()) throw new Error('Factory reload changed rendered layers');
                await canvas.loadFromJSON(json);
                canvas.renderAll();
                const after = canvas.toDataURL();
                const bounds = canvas.getObjects().map(o => o.getBoundingRect());
                if (!bounds.every(b => Object.values(b).every(Number.isFinite))) throw new Error('Invalid bounds');
                // The reported Path failure must stay fixed even when a source
                // file really contains visible paths, not just font outlines.
                const probes = [
                    new fabric.Path('M5 5 L30 5 L30 30 Z', {
                        fill:new fabric.Gradient({type:'linear', coords:{x1:0,y1:0,x2:30,y2:0},
                            colorStops:[{offset:0,color:'red'},{offset:1,color:'blue'}]}),
                        clipPath:new fabric.Rect({width:20,height:20}),
                    }),
                    new fabric.Ellipse({rx:10,ry:5}),
                    new fabric.Polyline([{x:0,y:0},{x:10,y:10}]),
                ];
                for (const probe of probes) {
                    const object = probe.toObject();
                    const type = resolveFabricObjectType(factories, object);
                    if (!type) throw new Error(`Unsupported canvas object type: ${object.type}`);
                    const {type: ignored, ...options} = await fabric.util.enlivenObjectEnlivables(object);
                    const restored = factories[type].create(options);
                    if (restored.type !== probe.type) throw new Error('Factory type changed');
                    canvas.add(restored);
                }
                canvas.renderAll();
                return {before, after, sameAfterReload:before === after,
                        count:bounds.length, bounds, extraShapeChecks:probes.length};
            }''', result)
            assert check['sameAfterReload'], 'Serialized/reloaded SVG layers must render identically'
            (args.output_dir/'imported.png').write_bytes(base64.b64decode(check['after'].split(',', 1)[1]))
            check.pop('before'); check.pop('after')
            print(json.dumps({'canvas': result['canvas'], 'summary': result['summary'],
                              'warnings': result['warnings'], 'editor': check}, ensure_ascii=False))
        finally:
            browser.close()


if __name__ == '__main__':
    main()

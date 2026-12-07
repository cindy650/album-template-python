"""Replay PSD font matching and real browser font loads without database writes."""
import argparse
import json
from pathlib import Path
import sys
import subprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config import settings
from backend.database import connect, dispose_pools
from backend.templates.psd_import import convert_psd, match_fonts
from backend.templates.image_map_renderer import _load_runtime
from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('psd', type=Path)
    parser.add_argument('--origin', default='http://127.0.0.1:3000')
    parser.add_argument('--frontend-root', type=Path)
    parser.add_argument('--render-preview', type=Path)
    args = parser.parse_args()
    result = convert_psd(args.psd.read_bytes())
    connection = connect(settings.mysql_url)
    try:
        connection.execute('START TRANSACTION READ ONLY')
        fonts = connection.execute('SELECT * FROM fonts WHERE enabled = 1 ORDER BY font_name').fetchall()
        result = match_fonts(result, fonts)
    finally:
        connection.rollback()
        connection.close()
        dispose_pools()
    runtime = _load_runtime(ROOT/'image-map-headless-renderer/python/render.py')
    bundle = None
    if args.frontend_root:
        build = subprocess.run(['node', '--input-type=module', '-e', '''
            import {build} from 'esbuild';
            const result = await build({stdin:{contents:`
                import {applyTextFont} from './src/modules/fontRuntime';
                globalThis.checkApplyTextFont = applyTextFont;
            `,resolveDir:process.cwd()},bundle:true,write:false,format:'iife',platform:'browser',
              define:{'import.meta.env':'{}'}});
            process.stdout.write(result.outputFiles[0].text);
        '''], cwd=args.frontend_root, capture_output=True)
        if build.returncode:
            raise RuntimeError(build.stderr.decode('utf-8', errors='replace'))
        bundle = build.stdout.decode('utf-8')
    with sync_playwright() as playwright:
        browser = runtime.launch_browser(playwright)
        try:
            page = browser.new_page()
            page.route(args.origin + '/**', lambda route: route.fulfill(content_type='text/html', body='<html></html>'))
            page.goto(args.origin + '/')
            if bundle:
                page.add_script_tag(content=bundle)
            failures = []
            console = []
            page.on('requestfailed', lambda request: failures.append({'url': request.url, 'error': request.failure}))
            page.on('console', lambda message: console.append(message.text) if message.type in {'error', 'warning'} else None)
            results = page.evaluate('''async fonts => {
                return Promise.all(fonts.map(async font => {
                    try {
                        if (globalThis.checkApplyTextFont) {
                            await checkApplyTextFont(font.fontFamily, font.fontUrl);
                        } else {
                            const face = new FontFace(font.fontFamily, `url(${JSON.stringify(font.fontUrl)})`);
                            await face.load(); document.fonts.add(face);
                        }
                        return {...font, loaded:true};
                    } catch(error) { return {...font, loaded:false, error:String(error)}; }
                }));
            }''', result['fonts'])
            print(json.dumps({'canvas': result['canvas'], 'fonts': results, 'networkFailures': failures, 'console': console}, ensure_ascii=False))
            assert all(font['loaded'] for font in results), 'Matched PSD fonts must load in the browser'
        finally:
            browser.close()
    if args.render_preview:
        session = runtime.ImageMapRendererSession(render_retry_attempts=1)
        try:
            rendered = session.render_document(result['layers'], png_path=args.render_preview, dpi=96)
            assert not any('加载失败' in str(w) for w in rendered.get('warnings', [])), rendered.get('warnings')
            print('Backend preview:', args.render_preview)
        finally:
            session.close()


if __name__ == '__main__':
    main()

"""Exercise the real rule inspector in Chromium with fixture data, no API/DB writes."""

import argparse
import json
import re
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.templates.image_map_renderer import _load_runtime
from playwright.sync_api import sync_playwright, expect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frontend-root', required=True, type=Path)
    parser.add_argument('--screenshot', type=Path)
    args = parser.parse_args()
    build = subprocess.run(['node', '--input-type=module', '-e', '''
      import {build} from 'esbuild';
      import ts from 'typescript';
      import {readFileSync} from 'node:fs';
      import assert from 'node:assert/strict';
      // Execute the actual save-payload function without loading editor workers.
      const pageSource = ts.createSourceFile('page.tsx',readFileSync(
        'src/modules/imageMapEditorTest/ImageMapEditorTestPage.tsx','utf8'),ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
      const payloadFunction = pageSource.statements.find(node => ts.isFunctionDeclaration(node) && node.name?.text === 'editorTemplatePayload');
      const payloadJs = ts.transpileModule(payloadFunction.getText(pageSource),{
        compilerOptions:{target:ts.ScriptTarget.ES2022}}).outputText;
      const makePayload = new Function(payloadJs+'; return editorTemplatePayload;')();
      const template={productId:4,sizeOptions:[{id:'9*6',layers:{objects:[]}},
        {id:'10*8',layers:{objects:[{id:'text-name',rules:'stale'}]}}]};
      const schemes=[{id:'9*6',label:'9*6'},{id:'10*8',label:'10*8'}];
      const payload=makePayload(template,4,{shopId:1,templateName:'Test'},schemes,'9*6',{objects:[]});
      assert.ok('layers' in payload.sizeOptions[0]);
      assert.ok(!('layers' in payload.sizeOptions[1]),'Inactive saves must not overwrite synchronized rules');
      const fieldsOnly=makePayload(template,4,{shopId:1,templateName:'Test'},schemes,'9*6');
      assert.ok(fieldsOnly.sizeOptions.every(option => !('layers' in option)));
      const editorSource=ts.createSourceFile('editor.tsx',readFileSync(
        'src/image-map-editor/editors/imagemap/ImageMapEditor.tsx','utf8'),ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
      const editorClass=editorSource.statements.find(node => ts.isClassDeclaration(node) && node.name?.text === 'ImageMapEditor');
      const collector=editorClass.members.find(node => node.name?.getText(editorSource) === 'getCanvasLayerRules');
      const collectorJs=ts.transpileModule('class RulesReader {'+collector.getText(editorSource)+'}',{
        compilerOptions:{target:ts.ScriptTarget.ES2022}}).outputText;
      const result = await build({stdin:{contents:`
        import React from 'react';
        import {createRoot} from 'react-dom/client';
        import {ConfigProvider, Form} from 'antd';
        import TextProperty from './src/image-map-editor/editors/imagemap/properties/TextProperty';
        import SyncRules from './src/image-map-editor/editors/imagemap/ImageMapLayerRulesSync';
        import {browserAlbumApi} from './src/api';
        import {httpClient} from './src/api/httpClient';
        const item = {id:'text-name', type:'textbox', superType:'text', rules:'', fontSize:24, fontFamily:'Arial'};
        const child = {id:'text-date',type:'textbox',rules:'提取日期'};
        ${collectorJs}
        const reader = new RulesReader();
        reader.canvasRef={canvas:{getObjects:()=>[
          {id:'workarea',rules:'never sync'},item,{getObjects:()=>[child]},
        ]}};
        globalThis.clearOtherRules=()=>{child.rules='';};
        const options = [{id:'9*6',label:'9*6',idIsPersisted:true},
          {id:'10*8',label:'10*8',idIsPersisted:true},{id:'12*12',label:'12*12',idIsPersisted:true},
          {id:'new',label:'未保存规格',idIsPersisted:false}];
        globalThis.requests=[];
        globalThis.failNext=false;
        httpClient.defaults.adapter = async config => {
          if (config.method !== 'post' || config.url !== '/size-templates/75/sync-layer-rules') throw new Error('Wrong endpoint');
          const payload = JSON.parse(config.data);
          globalThis.requests.push(payload);
          await new Promise(resolve => { globalThis.completeRequest=resolve; });
          if (globalThis.failNext) {globalThis.failNext=false;throw new Error('测试网络失败，请重试');}
          const results = [{size_option_id:'10*8',synced_count:2,updated_count:2,unchanged_count:0,
              synced_layer_ids:['text-name','text-date'],skipped:[]},
              {size_option_id:'12*12',synced_count:0,updated_count:0,unchanged_count:0,synced_layer_ids:[],
               skipped:[{layer_id:'text-name',reason:'target_layer_not_found'}]}]
            .filter(item => payload.target_size_option_ids.includes(item.size_option_id));
          return {status:200,statusText:'OK',headers:{},config,data:{success:true,code:'OK',message:'同步完成',error:null,data:{source_saved_count:1, source_skipped:[],
            synced_count:results.reduce((n,r)=>n+r.synced_count,0),
            updated_count:results.reduce((n,r)=>n+r.updated_count,0),
            skipped_count:results.reduce((n,r)=>n+r.skipped.length,0),results}}};
        };
        const syncRules = payload => browserAlbumApi.catalogSizeTemplates.syncLayerRules(75,payload);
        createRoot(document.getElementById('root')).render(
          <ConfigProvider><Form layout='vertical' onValuesChange={values => Object.assign(item, values)}>
            {TextProperty.render(undefined, undefined, item, {
              layerRulesSyncControl:<SyncRules sourceSizeOptionId='9*6' sourceLayer={item} getLayerRules={reader.getCanvasLayerRules}
                sizeOptions={options} syncRules={syncRules} />
            })}
          </Form></ConfigProvider>);
      `,loader:'tsx',resolveDir:process.cwd()},bundle:true,write:false,outfile:'fixture.js',format:'iife',platform:'browser',
        loader:{'.css':'empty','.svg':'dataurl'},define:{'process.env.NODE_ENV':'"production"','import.meta.env':'{}'}});
      process.stdout.write(result.outputFiles.find(file => file.path.endsWith('.js')).text);
    '''], cwd=args.frontend_root, capture_output=True)
    if build.returncode:
        raise RuntimeError(build.stderr.decode('utf-8', errors='replace'))
    runtime = _load_runtime(ROOT / 'image-map-headless-renderer/python/render.py')
    with sync_playwright() as playwright:
        browser = runtime.launch_browser(playwright)
        try:
            page = browser.new_page(viewport={'width': 1000, 'height': 850})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.set_content('<html><body><div id="root" style="width:380px;padding:16px"></div></body></html>')
            page.add_script_tag(content=build.stdout.decode('utf-8'))
            button = page.get_by_role('button', name='同步规则', exact=True)
            expect(button).to_be_enabled()
            rules = page.get_by_label('生成规则', exact=True)
            rules.fill('从订单定制内容中提取姓名')
            expect(button).to_be_enabled()
            if args.screenshot:
                args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                page.wait_for_timeout(200)
                page.screenshot(path=str(args.screenshot))
            button.click()
            dialog = page.get_by_role('dialog')
            expect(dialog.get_by_text('未保存规格', exact=True)).to_have_count(0)
            expect(dialog.get_by_label('10*8', exact=True)).to_be_checked()
            dialog.get_by_label('10*8', exact=True).click()
            expect(dialog.get_by_label('10*8', exact=True)).not_to_be_checked()
            dialog.get_by_role('button', name='同步到所选规格', exact=True).click()
            expect(dialog.get_by_role('button', name=re.compile(r'取\s*消'))).to_be_disabled()
            page.evaluate('completeRequest()')
            expect(dialog.get_by_text('目标规格没有对应图层', exact=False)).to_be_visible()
            requests = page.evaluate('requests')
            assert requests == [{'source_size_option_id':'9*6','target_size_option_ids':['12*12'],
                                 'layer_rules':[{'id':'text-name','rules':'从订单定制内容中提取姓名'},
                                                {'id':'text-date','rules':'提取日期'}]}], requests
            if args.screenshot:
                page.screenshot(path=str(args.screenshot.with_stem(args.screenshot.stem + '-result')))
            dialog.get_by_role('button', name=re.compile(r'完\s*成')).click()
            button.click()
            page.evaluate('failNext=true')
            dialog.get_by_role('button', name='同步到所选规格', exact=True).click()
            expect(dialog.get_by_role('button', name=re.compile(r'取\s*消'))).to_be_disabled()
            page.evaluate('completeRequest()')
            expect(dialog.get_by_text('无法连接到接口服务，请检查服务地址和网络。', exact=True)).to_be_visible()
            expect(dialog.get_by_role('button', name='同步到所选规格', exact=True)).to_be_enabled()
            dialog.get_by_label('12*12', exact=True).click()
            expect(dialog.get_by_label('12*12', exact=True)).not_to_be_checked()
            dialog.get_by_role('button', name='同步到所选规格', exact=True).click()
            expect(dialog.get_by_role('button', name=re.compile(r'取\s*消'))).to_be_disabled()
            page.evaluate('completeRequest()')
            expect(dialog.get_by_text('已同步 2 处，更新 2 处，跳过 0 项', exact=True)).to_be_visible()
            dialog.get_by_role('button', name=re.compile(r'完\s*成')).click()
            rules.fill('   ')
            expect(button).to_be_enabled()
            page.evaluate('clearOtherRules()')
            rules.fill(' ')
            expect(button).to_be_disabled()
            assert errors == [], errors
            print(json.dumps({'ok': True, 'requests': len(page.evaluate('requests')),
                              'checks': ['other layer enables sync', 'all unsaved rules submitted', 'nested layer included', 'workarea excluded', 'target selection',
                                         'unsaved target excluded', 'loading lock', 'skip details', 'retry',
                                         'success feedback', 'blank rule disabled', 'inactive layers omitted on save'], 'pageErrors': errors}, ensure_ascii=False))
        finally:
            browser.close()


if __name__ == '__main__':
    main()

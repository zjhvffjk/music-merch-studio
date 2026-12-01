import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'workbench'))


class BatchAssetExportTests(unittest.TestCase):
    def test_card_order_and_runtime_generation_recovery_switching(self):
        html = (ROOT / 'workbench/design.html').read_text()
        self.assertLess(html.index('id="batchAssetCard"'), html.index('id="batchProductCard"'))
        card = html.split('id="batchAssetCard"', 1)[1].split('</section>', 1)[0]
        self.assertIn('class="batchMockupSelect"', card)
        self.assertIn('id="batchPrintFiles"', card)
        self.assertIn('id="batchRawAssets"', card)
        helpers = html[html.index('function exportPrintRows'):html.index("$('#btnSpec').onclick")]
        selectors = html[html.index('function updateBatchSelectors'):html.index('let batchProductsDirty')]
        batch = html[html.index('async function runBatch()'):html.index('if(BATCH){')]
        js = r'''
const assert=require('node:assert/strict');
const nodes=new Map(), selects=[{replaceChildren(){},append(){}}];
const $=id=>{if(!nodes.has(id))nodes.set(id,{hidden:true,innerHTML:'',textContent:'',replaceChildren(){},querySelector(){return null;}});return nodes.get(id)};
const document={querySelectorAll:s=>s==='.batchMockupSelect'?selects:[],createElement:()=>({})};
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('"','&quot;').replaceAll('<','&lt;');
let BATCH=true,LAST=null,mockupPending=false,mockupDirty=false,batchRunning=false,batchMockups=[],batchList=[];
const ensureMockup=()=>{},startMockupExport=()=>{},renderBatch=()=>{},err=()=>{},renderBatchPrint=()=>{},generateAllBatchProducts=()=>{},showMod=()=>{},renderBatchDesign=()=>{};
const batchGalleryHtml=()=>'',location={origin:'http://localhost'};
const names=['封面.png','封面背面.png','右侧封.png','左侧封.png','左侧封背面.png','封底.png','内盘底.png','盘面.png'];
const assets=id=>({jid:id,sheetUrl:id+'/sheet',printPortraitUrl:id+'/portrait',printPortraitPdfUrl:id+'/pdf',printUrl:id+'/landscape',splitFiles:names.map(name=>({name,url:id+'/'+name}))});
let fetch=async(url,opts)=>({ok:true,json:async()=>assets(JSON.parse(opts.body).album)});
'''+helpers+selectors+batch+r'''
(async()=>{
 batchList=[{album:'one'},{album:'two'}];
 await runBatch();
 assert.equal(batchMockups.length,2);
 assert.equal($('#batchAssetCard').hidden,false);
 assert.equal(($('#batchRawAssets').innerHTML.match(/class="dlItem"/g)||[]).length,8);
 assert.equal(($('#batchPrintFiles').innerHTML.match(/class="dlItem"/g)||[]).length,4);
 selects[0].value='1'; selects[0].onchange();
 assert.equal(LAST.album,'two');
 assert.ok($('#batchRawAssets').innerHTML.includes('two/封面.png'));
 assert.ok(!$('#batchRawAssets').innerHTML.includes('one/'));
 assert.ok($('#batchPrintFiles').innerHTML.includes('two/portrait'));
 const meta={kind:'minicd-design-batch',albums:[1,2].map(n=>({...assets('old'+n),no:'0'+n,album:'old'+n,printPdfUrl:'old'+n+'/pdf'}))};
 fetch=async()=>({ok:true,json:async()=>meta});
 await recoverBatch('historic'); chooseBatchMockup(1);
 assert.equal(LAST.batchNo,'02');
 assert.ok($('#batchRawAssets').innerHTML.includes('old2/封面.png'));
 assert.ok($('#batchPrintFiles').innerHTML.includes('old2/pdf'));
 for(const id of ['#batchRawAssets','#batchPrintFiles']){
  const links=$ (id).innerHTML.match(/<a\b[^>]*>[^<]*<\/a>/g);
  assert.ok(links.length);
  links.forEach(link=>{assert.ok(!/\bdownload\b/.test(link));assert.ok(link.includes('target="_blank" rel="noopener">打开'));});
 }
 BATCH=false;renderBatchAssets(batchMockups[0]);assert.equal($('#batchAssetCard').hidden,true);
 LAST=assets('single');renderDownloads();assert.equal($('#batchAssetCard').hidden,true);
 assert.ok(!/\bdownload\b/.test($('#dlList').innerHTML));
})().catch(e=>{console.error(e);process.exit(1)});
'''
        result = subprocess.run(['node', '-e', js], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_history_state_only_returns_existing_files_with_album_prefix(self):
        import design_service as service
        class Handler:
            def _json(self, data, status=200):
                self.data, self.status = data, status
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / 'history'
            project.mkdir()
            meta = {'kind': 'minicd-design-batch', 'albums': [{'no': '01'}, {'no': '02'}]}
            (project / 'meta.json').write_text(json.dumps(meta))
            for name in service.SPLIT_PART_NAMES:
                (project / ('01-' + name)).touch()
            for name in ('★版面总览-1比1.png', '打印拼版-A4竖版7套.png', '打印拼版-A4竖版7套.pdf', '打印拼版-A4.png'):
                (project / ('01-' + name)).touch()
            (project / '02-封面.png').touch()
            handler = Handler()
            with patch.object(service, 'OUT_DIR', Path(folder)):
                service.handle(handler, '/api/design/state', {'jid': ['history']}, 'GET')
            self.assertEqual(handler.status, 200)
            first, second = handler.data['albums']
            self.assertEqual([f['name'] for f in first['splitFiles']], list(service.SPLIT_PART_NAMES))
            self.assertEqual(len(second['splitFiles']), 1)
            self.assertTrue(all('name=01-' in f['url'] for f in first['splitFiles']))
            for field in ('sheetUrl', 'printUrl', 'printPdfUrl', 'printLandscapeUrl'):
                self.assertTrue(first[field])
                self.assertEqual(second[field], '')
            self.assertEqual(json.loads((project / 'meta.json').read_text()), meta)

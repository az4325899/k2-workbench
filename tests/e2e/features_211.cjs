// Build web first. Host, sockets, images and AI calls are intercepted in an isolated browser.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
const dist = process.env.STUDIO_DIST || path.resolve(__dirname, '../../dist')
const cat = {
  state: { mode: 'idle', counts: {} }, projects: [{id: 1, name: '默认'}],
  batches: [{id: 11, name: '雨景'}], settings: { loraInstallDir: 'X:/mock/loras' },
  notes: {}, lib: [], combos: [], models: { clip: [], unet: [], vae: [] },
}
const stats = { total: 14, rated: 10, unrated: 4, average: 4.1, favorites: 7, favoriteRate: 50, five: 6, fiveRate: 60,
  samples: [{id: 30, rating: 5, fav: 1}, {id: 40, rating: 3, fav: 0}] }

async function main() {
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH || undefined})
  try {
    const page = await browser.newPage({viewport:{width:1366,height:768},serviceWorkers:'block'})
    page.setDefaultTimeout(4000)
    const calls=[], errors=[]
    page.on('pageerror', err=>errors.push(err.message))
    page.on('dialog', d=>d.accept())
    await page.addInitScript(()=>{
      window.WebSocket=class {close(){}}
      localStorage.setItem('ks_lastWs','lora')
      localStorage.setItem('ks_batch','11')
    })
    await page.route('**/*', async route=>{
      const req = route.request()
      const {hostname,pathname:url,searchParams} = new URL(req.url())
      if(hostname!=='studio.invalid') return route.abort()
      if(url==='/') return route.fulfill({path:path.join(dist,'index.html')})
      if(/^\/assets\/[\w.-]+\.(js|css)$/.test(url)) return route.fulfill({path:path.join(dist,url)})
      if(req.method()==='POST') calls.push([url,req.postDataJSON()])
      const respond=json=>route.fulfill({json:{ok:true,...json}})
      if(url==='/api/bootstrap'||url==='/api/batches') return respond(cat)
      if(url==='/api/scope') return respond({effective:{steps:10},global:{},tasks:[],mixed:[]})
      if(url==='/api/state') return respond(cat.state)
      if(url==='/api/thumb') return route.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"><rect width="30" height="20" fill="#48596c"/></svg>'})
      if(url==='/api/lora/recipe-stats') return respond({
        batch:0,scene:searchParams.get('scene'),summary:stats,
        groups:[{id:1,name:'清透雨景',items:[{name:'Rain',weight:.4,clipWeight:0}],exact:stats,members:{...stats,total:16,unrated:6}}],
        models:[{name:'Rain',...stats,bands:[{...stats,from:.4,to:.5}]}],
        combinationCount:1,combinations:[{...stats,names:['Rain','Glass']}]
      })
      if(url==='/api/civitai/settings') return respond({key:{configured:true},proxyMode:'custom',proxy:'local-proxy',
        effectiveProxy:'local-proxy',timeout:70,concurrency:3,speedLimit:5,installDir:'X:/mock/loras',nsfw:'Soft'})
      if(url==='/api/maintenance/backups') return respond({items:[],database:'studio.db',directory:'backup'})
      if(url==='/api/maintenance/scan') return respond({missingThumbs:1,total:1,missing:0,blocked:0,token:'demo',issues:[]})
      if(url==='/api/maintenance/recover-thumbs') return respond({restored:1,skipped:0,failed:0,errors:[]})
      if(url==='/api/creative/ai/profiles') return respond({items:[{id:7,name:'mock',model:'offline'}],active_id:7})
      if(url==='/api/creative/ai/generate') return respond({batch_id:8,items:[{index:0,status:'ok',prompt:'rain scene'}]})
      if(url==='/api/inspiration/queue/preview') return respond({token:'ticket',batch_id:11,stripMetadata:true,items:[],count:1})
      if(url==='/api/inspiration/queue/enqueue') {
        await new Promise(resolve=>setTimeout(resolve,200))
        return respond({added:1,started:false})
      }
      return respond({items:[],total:0,categories:[],tags:[]})
    })
    const button=name=>page.getByRole('button',{name,exact:true})
    const sent=url=>calls.filter(c=>c[0]===url).map(c=>c[1])
    await page.goto('http://studio.invalid/')
    await button('模型资源中心').click()
    await button('配方分析').click()
    await page.getByText('60%',{exact:true}).first().waitFor()
    await page.getByLabel('预设匹配方式').selectOption('members')
    assert.equal(await page.locator('.ranking tbody td').nth(1).innerText(),'16')
    await button('模型与权重').click()
    await page.locator('button.band').click()
    await button('取消区间').click()
    await button('常见组合').click()
    await button('Rain + Glass').waitFor()
    await button('系统设置').click()
    await button('模型服务').click()
    const fields=page.locator('fieldset').filter({has:page.locator('input[type=password]')})
    await fields.locator('input[type=password]').fill('demo')
    assert.deepEqual(await fields.locator('input[type=number]').evaluateAll(ns=>ns.map(n=>+n.value)),[70,3,5])
    await fields.getByText('保存',{exact:true}).click()
    await fields.locator('input[type=password]').fill('')
    assert.deepEqual(sent('/api/civitai/settings'),[{apiKey:'demo'}])
    await button('数据库维护').click()
    await button('扫描作品').click()
    await button('补建 1 张缩略图').click()
    await page.getByText(/已补建 1 张/).waitFor()
    assert.deepEqual(sent('/api/maintenance/recover-thumbs'),[{token:'demo',confirm:true}])
    await page.getByRole('dialog',{name:'系统设置'}).getByText('关闭',{exact:true}).click()
    await button('创作工作台').click()
    await button('AI 灵感抽卡').click()
    await button('AI 创作').click()
    await page.locator('.aibar select').nth(1).selectOption('upgrade')
    assert(await button('AI 生成').isDisabled())
    await page.locator('#upgrade-source').fill('mist')
    await button('AI 生成').click()
    await button('预览入队').click()
    assert.equal(sent('/api/creative/ai/generate')[0].source_prompt,'mist')
    await page.getByText(/批次 #11 · 配方混淆已开启/).waitFor()
    await button('加入批次').evaluate(b=>{b.click();b.click()})
    await page.getByRole('dialog',{name:'灵感抽卡'}).waitFor({state:'hidden'})
    assert.equal(sent('/api/inspiration/queue/enqueue').length,1)
    assert.deepEqual(errors,[])
    console.log('PASS recipe statistics, settings patch, maintenance consent, AI upgrade, duplicate confirm')
  } finally { await browser.close() }
}
main().catch(e=>{console.error(e);process.exitCode=1})

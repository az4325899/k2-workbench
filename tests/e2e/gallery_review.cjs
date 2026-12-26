// Offline gallery regression. Build web first. All network and WebSocket traffic is mocked.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
const dist = process.env.GALLERY_DIST || path.resolve(__dirname, '../../dist')
const rows = Array.from({ length: 5200 }, (_, i) => ({
  id: i + 1, batch_id: 11, name: '样片 ' + i, task_id: i + 1, created_at: 100, seed: i + 1,
  path: 'test/' + i + '.png', w: 800, h: [400, 600, 1100][i % 3], rating: 0, fav: 1, loras: '[]',
}))
const catalog = {
  state: { mode: 'idle', counts: {} }, projects: [{ id: 1, name: '未分组' }],
  batches: [{ id: 11, name: '原批次' }, { id: 90, name: '同参重绘' }],
  settings: { loraPresets: [] }, notes: {}, lib: [], combos: [], models: { clip: [], unet: [], vae: [] },
}
async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined })
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' })
  const errors = [], ratings = [], pages = [], deleted = []
  let failRating = false
  page.setDefaultTimeout(5000)
  page.on('pageerror', err => errors.push(err.stack || err.message))
  await page.addInitScript(() => {
    window.WebSocket = class { close() {} }
    localStorage.setItem('ks_lastWs', 'gallery')
    localStorage.setItem('ks_batch', '11')
  })
  await page.route('**/*', route => {
    const req = route.request(), { hostname, pathname: url, searchParams: q } = new URL(req.url())
    if (hostname !== 'studio.invalid') return route.abort()
    if (url === '/') return route.fulfill({ path: path.join(dist, 'index.html') })
    if (/^\/assets\/[\w.-]+\.(js|css)$/.test(url)) return route.fulfill({ path: path.join(dist, url) })
    const reply = json => route.fulfill({ json })
    const id = Number(q.get('id'))
    if (url === '/api/bootstrap' || url === '/api/batches') return reply(catalog)
    if (url === '/api/scope') return reply({ effective: { stripMetadata: true, steps: 8 }, global: {}, tasks: [], mixed: [] })
    if (url === '/api/state') return reply(catalog.state)
    if (url === '/api/export') return reply({ exported: 1, dest: 'export/mock', failed: [{ id: 2, error: '模拟文件缺失' }] })
    if (url === '/api/share/export') return reply({ private: true, exported: 2, failed: [], dest: 'share/mock' })
    if (url === '/api/share/inspect') return reply({ items: [{ id: 2, status: 'clean' }] })
    if (url === '/api/gallery/similar') return reply({ pairs: [{ ids: [1, 2], distance: 1 }], examined: 2, skipped: 0 })
    if (url === '/api/gallery/regen-policy') return reply({ batch: 90, stripMetadata: false })
    if (url === '/api/gallery/revision') return reply({ revision: 1 })
    if (url === '/api/gallery/facets') return reply({ models: [], sources: [{ v: 'manual', n: 1 }], tags: [], ratios: [] })
    if (url === '/api/full' || url === '/api/thumb') return route.fulfill({ contentType: 'image/svg+xml', body:
      '<svg width="800" height="400" xmlns="http://www.w3.org/2000/svg"><rect width="100%" height="100%" fill="#354750"/></svg>' })
    if (url === '/api/images') {
      const offset = Number(q.get('offset')), limit = Number(q.get('limit'))
      if (q.get('compact') === '2') pages.push(Object.fromEntries(q))
      return reply({ items: rows.slice(offset, offset + limit), total: rows.length, limit, offset, has_more: +(offset + limit < rows.length),
        anchor_offset: rows.findIndex(r => r.id === Number(q.get('anchor_id'))) })
    }
    if (url === '/api/image/detail') return reply({ image: rows.find(r => r.id === id), params: {}, prompts: { final: 'sky' }, loras: [] })
    if (url === '/api/image/rate') {
      const patch = req.postDataJSON()
      ratings.push(patch)
      if (failRating) return route.fulfill({ status: 500, json: { detail: 'mock rating error' } })
      return reply({ image: Object.assign(rows.find(r => r.id === patch.id), patch) })
    }
    if (url === '/api/image/delete') {
      const { ids } = req.postDataJSON()
      deleted.push(...ids)
      rows.splice(rows.findIndex(r => r.id === ids[0]), 1)
      return reply({ trashed: 1, failed: [], trashIds: [71] })
    }
    if (url === '/api/images/refine-favorites') return reply({ tasks: [77], existing: [], skipped: [], batch: 90, stripMetadata: false })
    return reply({ items: [], total: 0 })
  })
  const card = id => page.locator('figure[data-gid="' + id + '"]')
  const button = name => page.getByRole('button', { name })
  const shown = id => page.locator('.vw .layer img.a[data-id="' + id + '"]').waitFor()
  try {
    await page.goto('https://studio.invalid/')
    await card(1).click()
    await page.keyboard.press('ArrowRight')
    assert.equal(await page.locator('.card.cur').getAttribute('data-gid'), '2')
    await page.keyboard.press('5')
    await card(2).locator('.rating-badge').waitFor()
    assert.deepEqual(ratings[0], { id: 2, rating: 5 })
    await page.keyboard.press('Delete')
    await page.getByRole('dialog').getByText('作品 #2', { exact: true }).waitFor()
    await page.getByRole('dialog').getByText(/关联锐化副本/).waitFor()
    await page.keyboard.press('Escape')
    await page.keyboard.press('Space')
    await shown(2)
    await button(/自动下一张/).click()
    failRating = true
    await page.keyboard.press('3')
    await page.getByText(/mock rating error/).waitFor()
    await shown(2)
    failRating = false
    await page.keyboard.press('4')
    await shown(3)
    await page.keyboard.press('f')
    await shown(4)
    await page.keyboard.press('Delete')
    await button('确认移入回收站').click()
    await shown(5)
    assert.deepEqual(deleted, [4])
    await page.keyboard.press('Escape')
    assert.equal(await page.locator('.card.cur').getAttribute('data-gid'), '5')
    await page.keyboard.press('Control+a')
    await page.getByText(/已选本次加载的/).waitFor()
    await page.keyboard.press('Escape')
    await card(1).click({ modifiers: ['Control'] })
    await card(2).click({ modifiers: ['Control'] })
    await button('导出原图').click()
    await page.locator('.toast').getByText(/成功 1 张.*失败 1 张.*模拟文件缺失/).waitFor()
    await button('无损分享副本').click()
    await page.getByRole('dialog').getByText(/share\/mock/).waitFor()
    await page.keyboard.press('Escape')
    await button('参数对比').click()
    await page.getByRole('dialog').getByText('仅看不同').waitFor()
    await page.keyboard.press('Escape')
    await button('选中查重').click()
    await page.getByRole('dialog').getByText('对比参数').waitFor()
    await page.keyboard.press('Escape')
    await card(2).click({ button: 'right' })
    await page.locator('.ctxmenu').getByText('隐私检查').click()
    await page.getByRole('dialog').getByText(/#2.*无额外元数据/).waitFor()
    await page.keyboard.press('Escape')
    await page.keyboard.press('Escape')
    await button('高级筛选').click()
    await page.getByLabel('精确宽度').fill('800')
    await page.getByLabel('精确高度').fill('600')
    await page.getByLabel('生成来源').selectOption('manual')
    await page.getByLabel('来源标签').fill('天空')
    await card(1).waitFor()
    for (const [key, value] of Object.entries({ w: '800', h: '600', tag: '天空', source: 'manual' })) assert.equal(pages.at(-1)[key], value)
    await button('重置高级条件').click()
    await card(1).waitFor()
    await button('布局设置').click()
    for (const n of ['3', '5']) {
      await page.getByLabel('列数', { exact: true }).selectOption(n)
      const columns = await page.locator('.grid .card').evaluateAll(els => new Set(els.map(el => el.offsetLeft)).size)
      assert.equal(columns, Number(n))
    }
    await page.getByLabel('列数', { exact: true }).selectOption('0')
    await button('瀑布流').click()
    await page.locator('.gstage').evaluate(el => { el.scrollTop = 800; window.dispatchEvent(new Event('pagehide')) })
    // Simulate returning to a deep gallery position with a shifted index.
    await page.addInitScript(() => {
      const p = JSON.parse(sessionStorage.getItem('ks_g_position'))
      sessionStorage.setItem('ks_g_position', JSON.stringify({ ...p, id: 2991, index: 2988 }))
    })
    pages.length = 0
    await page.reload()
    await card(2991).waitFor()
    await page.waitForFunction(() => document.querySelector('.gstage')?.scrollTop > 50000)
    assert.ok(pages.length <= 5, JSON.stringify(pages))
    assert.ok(await page.locator('figure.card').count() < 120)
    const restored = await page.locator('figure.card').count()
    await card(2991).click({ modifiers: ['Control'] })
    await page.locator('.gdetail').waitFor()
    await page.waitForFunction(() => {
      const rect = document.querySelector('[data-gid="2991"]')?.getBoundingClientRect()
      const stage = document.querySelector('.gstage').getBoundingClientRect()
      return rect && rect.bottom > stage.top && rect.top < stage.bottom
    })
    await page.keyboard.press('Space')
    await shown(2991)
    await page.locator('.strip [aria-current=true]').waitFor()
    assert.ok(await page.locator('.strip button').count() <= 81)
    await page.keyboard.press('Escape')
    await button(/精修选中收藏/).click()
    await page.getByRole('radio', { name: /同参重绘/ }).check()
    await page.getByText(/PNG 将保留提示词/).waitFor()
    await button('创建重绘任务').click()
    await button('去任务中心').click()
    assert.equal(await page.getByLabel('筛选任务批次').inputValue(), '90')
    assert.deepEqual(errors, [])
    console.log('PASS keyboard targets, preview, auto-advance/error, trash, Ctrl+A, compound filters, masonry, privacy, batch, restore:', { pages: pages.length, restored })
  } catch (e) {
    console.error(errors, await page.locator('body').innerText().then(x => x.slice(-650)))
    throw e
  } finally { await browser.close() }
}
main().catch(e => { console.error(e); process.exitCode = 1 })

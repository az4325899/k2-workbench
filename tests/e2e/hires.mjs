// 仅依赖前端页面，全部 API 使用模拟数据，不接触用户的图片、任务或 ComfyUI。
import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined })
const page = await browser.newPage({ viewport: { width: 1366, height: 768 } })
page.setDefaultTimeout(6000)
const errors = [], plans = [], submissions = [], runs = []
page.on('pageerror', err => errors.push(err.message))
await page.addInitScript(() => localStorage.setItem('ks_lastWs', 'gallery'))
const state = { mode: 'idle', counts: {}, current: null }
const images = [91, 8, 7, 6, 5].map(id => ({
  id, batch_id: 1, task_id: id, name: '作品 ' + id, w: 1920, h: 1080,
  seed: id, fav: 0, rating: 0, created_at: 100, loras: '[]', ratio: '16:9',
}))
const snapshot = id => JSON.stringify({ upDen: id === 8 ? 0.31 : 0.46, upSampler: 'euler', upScheduler: 'normal' })
await page.route('**/api/**', route => {
  const req = route.request()
  const { pathname, searchParams } = new URL(req.url())
  const id = Number(searchParams.get('id'))
  const reply = (json, status = 200) => route.fulfill({ json, status })
  if (pathname === '/api/bootstrap') return reply({
    batches: [{ id: 1, name: '样片' }], settings: {}, notes: {}, lib: [], state, comfy: true,
    models: { unet: [], clip: [], vae: [] },
  })
  if (pathname === '/api/state') return reply(state)
  if (pathname === '/api/capabilities') return reply({ samplers: ['euler', 'er_sde'], schedulers: ['normal', 'karras'], stale: false })
  if (pathname === '/api/gallery/facets') return reply({ models: [], sources: [], ratios: [], tags: [] })
  if (pathname === '/api/images') {
    // 只有画廊能看到旧图，二采最近一页只含 #91。
    const items = searchParams.get('compact') === '2' ? images : images.slice(0, 1)
    return reply({ items, total: items.length, has_more: 0, offset: 0 })
  }
  if (pathname === '/api/full' || pathname === '/api/thumb') return route.fulfill({
    contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"/>',
  })
  if (pathname === '/api/image/detail') return reply({
    image: images.find(im => im.id === id), prompts: { final: 'scene ' + id }, params: {}, loras: [],
  })
  if (pathname === '/api/image/snapshot') return reply({ snapshot: snapshot(id) })
  if (pathname === '/api/images/hires-plan') {
    const plan = req.postDataJSON()
    plans.push(plan)
    if (plan.rounds === 2) return reply({ detail: '安全分辨率放大只支持 1 轮' }, 422)
    return reply({ size: [2592, 1456], sample: [2592, 1456], targets: [{ w: 2592, h: 1456 }], safe: false })
  }
  const hires = pathname.match(/^\/api\/images\/(\d+)\/hires$/)
  if (hires) {
    const source = Number(hires[1])
    submissions.push({ source, ...req.postDataJSON() })
    if (source === 6) return reply({ detail: '缺少生成快照' }, 422)
    return reply({ ok: true, batch: 1, tasks: source === 7 ? [] : [100 + source], existing: source === 7 ? [107] : [] })
  }
  if (pathname === '/api/run') { runs.push(req.postDataJSON()); return reply({ ok: true }) }
  if (pathname === '/api/tasks') return reply({
    items: [{ id: 108, batch_id: 1, status: 'failed', error: '显存不足' }, { id: 107, batch_id: 1, status: 'completed' }], total: 2,
  })
  return reply({})
})

try {
  await page.goto(process.env.BASE || 'http://127.0.0.1:8788')
  const workspace = page.locator('.hs')
  const send = async ids => {
    for (const id of ids) await page.locator(`figure[data-gid="${id}"] .pick`).click()
    await page.locator('.gsel').getByText('送去二采', { exact: true }).click()
    await workspace.locator('.submit:enabled').waitFor()
  }
  await send([8])
  assert.equal(await workspace.locator('.preview img').getAttribute('src'), '/api/full?id=8')
  assert.equal(await workspace.locator('.thumb').count(), 1)
  assert.equal(submissions.length, 0)
  await page.locator('nav button[aria-label="作品画廊"]').click()
  await send([8, 7, 6, 5])
  const before = plans.length
  await workspace.getByLabel('加入二采 5').uncheck()
  await workspace.getByLabel('选择作品 7').click()
  assert.equal(await workspace.getByLabel('首轮重绘强度').inputValue(), '0.46')
  assert.match(await workspace.locator('.submit').innerText(), /3 张/)
  await workspace.locator('.grid2 select').nth(1).selectOption({ label: '2 轮（更慢）' })
  await workspace.getByText(/已自动切回/).waitFor()
  await workspace.locator('.submit:enabled').waitFor()
  assert.deepEqual(plans.slice(before).map(plan => plan.rounds), [2, 1])
  await workspace.locator('.advtoggle').click()
  for (const [index, value] of ['er_sde', 'karras'].entries()) {
    await workspace.locator('.ss .selbtn').nth(index).click()
    await workspace.locator('.ss .opt').filter({ hasText: value }).click()
  }
  await workspace.locator('.submit').click()
  await workspace.locator('.notice').filter({ hasText: '提交失败 1 张' }).waitFor()
  await workspace.locator('.failures summary').click()
  await workspace.locator('.failures').getByText(/显存不足/).waitFor()
  assert.match(await workspace.locator('.failures').innerText(), /缺少生成快照/)
  assert.deepEqual(submissions.map(s => [s.source, s.denoise]), [[8, 0.31], [7, 0.46], [6, 0.46]])
  assert.ok(submissions.every(s => s.rounds === 1 && s.sampler === 'er_sde' && s.scheduler === 'karras'
    && s.seedMode === 'keep' && !('steps' in s) && !('cfg' in s)))
  assert.deepEqual(runs, [{ batch: 1, ids: [108], mode: 'append' }])
  assert.match(await workspace.locator('.submit').innerText(), /1 张/)
  assert.ok(await workspace.getByLabel('加入二采 6').isChecked())
  assert.deepEqual(errors, [])
  console.log('PASS 画廊单图及多图二采、尺寸回退、逐图继承、仅追加新任务、失败明细和重试选择')
} finally {
  await browser.close()
}

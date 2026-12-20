// 依赖已启动的工作台。作品、详情和删除均使用模拟数据，禁止写入用户图库。
import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined })
const page = await browser.newPage({ viewport: { width: 1366, height: 768 } })
const items = [31, 25, 18].map(id => ({
  id, name: '样片 ' + id, batch_id: 1, task_id: id, seed: id, w: 1920, h: 1080,
  rating: 0, fav: 0, created_at: 100, loras: '[]', ratio: '16:9', prompt: 'scene, sky',
}))
let deleted
const errors = []
let releaseNext
const slowNext = new Promise(resolve => { releaseNext = resolve })
await page.addInitScript(() => {
  window.addEventListener('contextmenu', e => {
    window.viewerContext = { tag: e.target.tagName, id: e.target.dataset.id, prevented: e.defaultPrevented }
  })
})
page.on('pageerror', err => errors.push(err.message))
await page.route('**/api/**', async route => {
  const req = route.request()
  const { pathname, searchParams } = new URL(req.url())
  const id = Number(searchParams.get('id'))
  if (pathname === '/api/image/delete') {
    deleted = req.postDataJSON()
    return route.fulfill({ json: { trashed: 1, failed: [], trashIds: [901] } })
  }
  if (req.method() !== 'GET') return route.fulfill({ json: {} })
  if (pathname === '/api/images') {
    return route.fulfill({ json: { items, total: items.length, has_more: 0, offset: 0, limit: 60 } })
  }
  if (pathname === '/api/full' || pathname === '/api/thumb') {
    if (pathname === '/api/full' && id === 25) await slowNext
    return route.fulfill({ contentType: 'image/svg+xml', body:
      `<svg width="1920" height="1080" xmlns="http://www.w3.org/2000/svg"><rect width="100%" height="100%" fill="${id === 31 ? '#673730' : '#3d5769'}"/></svg>` })
  }
  if (pathname === '/api/image/detail') {
    return route.fulfill({ json: {
      image: { ...items[0], id }, sourceImageId: id === 31 ? 7 : undefined,
      prompts: { final: 'scene, sky' }, params: { ratio: '16:9', upMode: 'direct', up: 2 },
      samplingStages: [{ seed: id, negativeMode: 'zero' }, ...(id === 31 ? [{ seed: id + 1, negativeMode: 'text' }] : [])],
      hires: id === 31 ? { scaleMode: 'pixel' } : undefined,
      loras: [
        { name: 'light', weight: 1, clipWeight: id === 31 ? 0.4 : 0.7 },
        { name: 'light', weight: 0.5, clipWeight: 0 },
      ],
    } })
  }
  return route.continue()
})
const viewer = page.locator('.vw')
const image = side => viewer.locator('img.' + side)
const shown = (side, id) => viewer.locator('img.' + side + '[src="/api/full?id=' + id + '"]').waitFor({ state: 'visible' })
const bounds = () => image('a').boundingBox()
const drag = async (x, y, dx) => {
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + dx, y, { steps: 5 })
  await page.mouse.up()
}
try {
  await page.goto(process.env.BASE || 'http://127.0.0.1:8788')
  await page.locator('nav button[aria-label="作品画廊"]').click()
  await page.locator('figure.card').first().dblclick()
  await shown('a', 31)
  await page.mouse.click(650, 350, { button: 'right' })
  assert.deepEqual(await page.evaluate(() => window.viewerContext), { tag: 'IMG', id: '31', prevented: false })
  // 慢请求不能提前移除旧图，更不能在连按两次后把画面抢回去。
  const before = await bounds()
  await page.keyboard.press('ArrowRight')
  await viewer.locator('img.buffer[data-id="25"]').waitFor({ state: 'attached' })
  assert.equal(await image('a').getAttribute('data-id'), '31')
  assert.deepEqual(await bounds(), before)
  assert.equal(await viewer.locator('.recycle').isDisabled(), true)
  await page.keyboard.press('ArrowRight')
  await shown('a', 18)
  releaseNext()
  await viewer.locator('.strip button').first().click()
  await shown('a', 31)
  await page.waitForFunction(() => {
    const warm = document.querySelector('.vw img.buffer[data-id="25"]')
    return warm?.complete && warm.naturalWidth > 0
  })
  assert.equal(await image('a').getAttribute('data-id'), '31')
  await viewer.getByText('100%', { exact: true }).first().click()
  assert.equal((await bounds()).width, 1920)
  await viewer.getByText('适应', { exact: true }).click()
  const fit = await bounds()
  assert.ok(fit.width < 1366 && fit.width > 800)
  await page.keyboard.press('c')
  await viewer.getByText('B · 源图 #7').waitFor()
  await viewer.locator('.strip button').nth(1).click()
  await page.keyboard.press('ArrowRight')
  await shown('b', 18)
  assert.equal(await image('b').getAttribute('src'), '/api/full?id=18')
  assert.equal(await image('a').getAttribute('src'), '/api/full?id=31')
  await viewer.getByText('对比源图').click()
  await shown('b', 7)
  assert.equal(await image('b').getAttribute('src'), '/api/full?id=7')
  await page.mouse.move(350, 320)
  await page.mouse.wheel(0, -100)
  await page.waitForFunction(w => document.querySelector('.vw .ab img.a').offsetWidth > w + 10, fit.width)
  const zoomed = await bounds()
  assert.equal((await image('b').boundingBox()).width, zoomed.width)
  await drag(350, 320, 100)
  const moved = await bounds()
  assert.equal(Math.round(moved.x - zoomed.x), 100)
  assert.equal((await image('b').boundingBox()).x, moved.x)
  const slider = viewer.getByRole('slider')
  assert.equal(await slider.getAttribute('aria-valuenow'), '50')
  const line = await slider.boundingBox()
  await drag(line.x + line.width / 2, 320, -150)
  assert.ok(Number(await slider.getAttribute('aria-valuenow')) < 45)
  assert.deepEqual(await bounds(), moved)
  await page.keyboard.press('d')
  await viewer.getByText('2 · 负面条件').waitFor()
  assert.match(await viewer.locator('.diff').innerText(), /后置二采 · 像素[\s\S]+直出/)
  assert.equal(await viewer.locator('.lora').count(), 2)
  assert.match(await viewer.locator('.lora.changed').innerText(), /CLIP 0\.4[\s\S]+CLIP 0\.7/)
  if (process.env.SHOT_DIR) await page.screenshot({ path: process.env.SHOT_DIR + '/viewer.png' })
  await page.keyboard.press('Escape')
  await viewer.getByText('移入回收站').click()
  await shown('a', 25)
  assert.deepEqual(deleted, { ids: [31], mode: 'trash', batch: 1 })
  assert.deepEqual(errors, [])
  console.log('PASS  慢加载保留旧图、快速切换、右键原图、大图缩放、独立切换 B、跨页源图、同步平移、分割线、参数差异、回收后切图')
} finally {
  releaseNext()
  await browser.close()
}

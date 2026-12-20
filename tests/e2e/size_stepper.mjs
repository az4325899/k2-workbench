// 只使用工作台的静态前端；延迟保存和回读均由浏览器模拟，不改本机批次。
import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined })
const page = await browser.newPage({ viewport: { width: 1500, height: 950 } })
page.setDefaultTimeout(6000)
const errors = []
page.on('pageerror', e => errors.push(e.message))
await page.routeWebSocket('**/*', ws => ws.close())
await page.addInitScript(() => localStorage.setItem('ks_outputRatioLock', '1'))
const batch = { outW: 1208, outH: 904, ratio: '4:3', upMode: 'direct' }
const writes = []
let release
const firstSave = new Promise(resolve => { release = resolve })
let fail = false
await page.route('**/api/**', async route => {
  const req = route.request()
  const path = new URL(req.url()).pathname
  const respond = json => route.fulfill({ json })
  if (path === '/api/bootstrap') return respond({
    batches: [{ id: 1, name: 'Test' }], settings: {}, state: {},
    models: { unet: [], clip: [], vae: [] }, notes: {}, lib: [],
  })
  if (path === '/api/scope') return respond({
    global: {}, batch, tasks: [], mixed: [], effective: batch, plan: { fw: batch.outW, fh: batch.outH },
  })
  if (path === '/api/param') {
    const { patch, scope, batch: id } = req.postDataJSON()
    if (!patch || scope !== 'batch' || id !== 1) errors.push('错误的尺寸写入目标')
    writes.push(patch)
    if (writes.length === 1) await firstSave
    if (fail) return route.fulfill({ status: 503, json: { detail: '模拟写入失败' } })
    Object.assign(batch, patch)
    return respond({ layer: 'batch', effective: patch })
  }
  return respond({ items: [], total: 0 })
})

const row = page.locator('.whrow')
const values = () => row.locator('input').evaluateAll(els => els.map(el => el.valueAsNumber))
const plus = row.getByRole('button', { name: '增加宽度' })
const waitSaved = () => page.waitForFunction(() => !document.querySelector('.ratio-lock').disabled)
try {
  await page.goto(process.env.BASE || 'http://127.0.0.1:8788')
  await page.locator('.param-nav [title="尺寸"]').click()
  await waitSaved()
  assert.deepEqual(await values(), [1208, 904])
  await page.evaluate(() => {
    const input = document.querySelector('.whrow input')
    const frames = window.sizeFrames = []
    const sample = () => {
      frames.push(input.readOnly ? -1 : input.valueAsNumber)
      window.animation = requestAnimationFrame(sample)
    }
    sample()
  })

  await plus.hover()
  await page.mouse.down()
  await page.waitForFunction(() => document.querySelector('.whrow input').valueAsNumber >= 1240)
  assert.equal(writes.length, 0)
  assert.ok(await page.locator('.ratio-lock, .ratios button, .tiers button')
    .evaluateAll(els => els.every(el => getComputedStyle(el).opacity === '1')), '尺寸区按钮不能随步进变暗')
  await page.mouse.move(50, 50)
  await page.mouse.up()
  const [w, h] = await values()
  assert.equal(h, Math.round(w * 904 / 1208 / 8) * 8)
  await page.waitForTimeout(180)
  assert.deepEqual(await values(), [w, h])
  assert.equal(writes.length, 1)

  // 上一笔还没返回，继续点击，不能复位、锁住箭头或丢步。
  await plus.click()
  await plus.click()
  assert.equal((await values())[0], w + 16)
  release()
  await waitSaved()
  const frames = await page.evaluate(() => { cancelAnimationFrame(window.animation); return window.sizeFrames })
  assert.ok(frames.every((v, i) => v >= 1208 && (!i || v >= frames[i - 1])), '有回跳或短暂只读帧')
  assert.equal(batch.outW, w + 16)
  assert.deepEqual(await values(), [batch.outW, batch.outH])

  await row.locator('.ratio-lock').click()
  const height = row.getByRole('spinbutton', { name: '高' })
  await height.focus()
  const oldHeight = batch.outH
  await page.keyboard.down('ArrowDown')
  await page.waitForFunction(h => document.querySelectorAll('.whrow input')[1].valueAsNumber <= h - 24, oldHeight)
  await page.keyboard.up('ArrowDown')
  await waitSaved()
  assert.deepEqual(await values(), [w + 16, batch.outH])
  assert.ok(batch.outH <= oldHeight - 24)
  await height.fill('1027')
  await height.press('Enter')
  await waitSaved()
  assert.equal(batch.outH, 1024)
  fail = true
  await plus.click()
  await waitSaved()
  await page.getByText(/写入尺寸失败：模拟写入失败/).first().waitFor()
  assert.deepEqual(await values(), [w + 16, 1024])
  assert.deepEqual(errors, [])
  console.log('PASS 长按、移出松手、慢回包不回闪、连续点击、宽高联动、键盘、对齐及失败回退')
} finally {
  release()
  await browser.close()
}

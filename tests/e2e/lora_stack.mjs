// 仅使用已构建的工作台前端；所有 API（包含写请求）均在浏览器内模拟。
import assert from 'node:assert/strict'
import { chromium } from 'playwright'

const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH || undefined })
const page = await browser.newPage({ viewport: { width: 1500, height: 950 } })
page.setDefaultTimeout(6000)
const errors = []
page.on('pageerror', e => errors.push(e.message))
await page.routeWebSocket('**/*', ws => ws.close())
const items = names => [...names].map(name => ({ name, weight: 0.5, clipWeight: 0, on: true }))
const batches = { 1: items('ABCDEF'), 2: items('XY') }
const writes = []
let release
const firstSave = new Promise(resolve => { release = resolve })
let fail = false
await page.route('**/api/**', async route => {
  const req = route.request()
  const { pathname, searchParams } = new URL(req.url())
  const respond = json => route.fulfill({ json })
  if (pathname === '/api/bootstrap') return respond({
    batches: [{ id: 1, name: 'Six' }, { id: 2, name: 'Two' }],
    settings: {}, models: { unet: [], clip: [], vae: [] }, notes: {}, lib: [], state: {},
  })
  if (pathname === '/api/scope') {
    const batch = { loraMode: 'fixed', loraFixed: batches[searchParams.get('batch')] }
    return respond({ global: {}, batch, effective: batch, tasks: [], mixed: [] })
  }
  if (pathname === '/api/param') {
    const { key, value, batch, scope } = req.postDataJSON()
    if (key !== 'loraFixed' || scope !== 'batch') errors.push('意外写入：' + key + '/' + scope)
    writes.push(value.map(l => l.name).join(''))
    if (writes.length === 1) await firstSave
    if (fail) return route.fulfill({ status: 503, json: { detail: '模拟写入失败' } })
    batches[batch] = value
    return respond({ layer: 'batch', effective: value })
  }
  return respond({ items: [], total: 0 })
})

const cards = page.locator('.sec-lora .lrow')
const removeFirst = () => cards.first().getByTitle('移除', { exact: true }).click()
const saved = () => page.locator('.genstate').filter({ hasNotText: '正在保存生成参数' }).waitFor()
async function check(names) {
  const label = '固定 · ' + names.length + ' 个'
  assert.equal(await page.locator('.sec-lora .gsum').innerText(), label)
  assert.equal(await page.locator('.readoutbar .ro').last().locator('b').innerText(), label)
  assert.deepEqual(await cards.locator('.nm').allTextContents(), [...names])
  assert.equal(await page.locator('.sec-lora .sum').innerText(), '合计 ' + (names.length / 2).toFixed(2))
}

try {
  await page.goto(process.env.BASE || 'http://127.0.0.1:8788')
  await page.locator('.param-nav [title="LoRA"]').click()
  await cards.nth(5).waitFor()
  await check('ABCDEF')
  await removeFirst()
  await check('BCDEF')
  await removeFirst()
  await check('CDEF')
  release()
  await saved()
  assert.deepEqual(writes, ['BCDEF', 'CDEF'])
  await check('CDEF')

  await page.getByLabel('生成目标批次').selectOption('2')
  await cards.first().getByText('X', { exact: true }).waitFor()
  await check('XY')
  fail = true
  await removeFirst()
  await page.locator('.generr').filter({ hasText: '模拟写入失败' }).waitFor()
  await check('XY')
  fail = false
  await removeFirst()
  await saved()
  await check('Y')
  await removeFirst()
  await saved()
  await check('')
  await page.locator('.sec-lora .stack .none').waitFor()
  assert.deepEqual(batches[1], items('CDEF'))
  assert.deepEqual(batches[2], [])
  assert.deepEqual(errors, [])
  console.log('PASS LoRA 连续移除、切换批次、失败回退、重试和清空')
} finally {
  release()
  await browser.close()
}

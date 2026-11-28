// 模型资源中心：视图切换 / 密度 / 本地资产多选 / 连点拉样图不被旧响应拉回
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const SHOT = process.env.SHOT_DIR
const out = []
const rec = (n, ok, d = '') => { out.push({ n, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${d ? '  —  ' + d : ''}`) }

const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1600, height: 980 } })
const errs = []
p.on('pageerror', e => errs.push(e.message))
p.on('response', r => { if (r.status() >= 500) errs.push('HTTP500 ' + r.url()) })

await p.goto(BASE + '/', { waitUntil: 'networkidle' })
await p.waitForTimeout(2000)
await p.evaluate(() => {
  const b = Array.from(document.querySelectorAll('nav.rail button')).find(x => (x.title || '').includes('模型资源中心'))
  b?.click()
})
await p.waitForTimeout(3500)

// 1) 网格 / 列表切换
const gridCard = async () => p.evaluate(() => {
  const g = Array.from(document.querySelectorAll('.grid')).find(x => x.offsetParent !== null)
  const f = g?.querySelector('figure')
  if (!f) return null
  return { w: Math.round(f.getBoundingClientRect().width), h: Math.round(f.getBoundingClientRect().height),
           cols: getComputedStyle(g).gridTemplateColumns.split(' ').length }
})
const g1 = await gridCard()
await p.getByRole('button', { name: /列表/ }).click()
await p.waitForTimeout(600)
const list = await p.evaluate(() => {
  const g = Array.from(document.querySelectorAll('.grid')).find(x => x.offsetParent !== null)
  const f = g?.querySelector('figure')
  return { isList: g?.classList.contains('list'), h: f ? Math.round(f.getBoundingClientRect().height) : 0 }
})
rec('切换到列表视图', !!list.isList, JSON.stringify(list))
if (SHOT) await p.screenshot({ path: SHOT + '/r22_online_list.png' })
await p.getByRole('button', { name: /网格/ }).click()
await p.waitForTimeout(600)

// 2) 密度滑块
const setDen = async v => {
  await p.evaluate(val => {
    const i = document.querySelector('.denbox input')
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(i, String(val))
    i.dispatchEvent(new Event('input', { bubbles: true }))
  }, v)
  await p.waitForTimeout(600)
  return gridCard()
}
const d150 = await setDen(150)
const d340 = await setDen(340)
rec('密度改变卡片宽度', d150.w > 0 && d340.w > d150.w * 1.4, `${d150.w}px → ${d340.w}px`)
await setDen(200)

// 3) 本地资产多选
await p.getByRole('button', { name: '本地资产' }).click()
await p.locator('.asset').first().waitFor()
const assetCount = await p.locator('.asset').count()
const typeFilter = p.getByRole('combobox', { name: 'LoRA 类型', exact: true })
const concreteTypes = await typeFilter.locator('option:not([value=""]):not([value="unclassified"])').count()
if (concreteTypes) {
  await typeFilter.selectOption({ index: 1 })
  const filtered = await p.locator('.asset').count()
  await typeFilter.selectOption('')
  rec('LoRA 类型匹配真实资产，清空可恢复', filtered > 0 && (await p.locator('.asset').count()) === assetCount,
    `${assetCount} → ${filtered} → ${assetCount}`)
}
await p.setViewportSize({ width: 1280, height: 720 })
await p.locator('.asset').first().click()
const toolbar = await p.locator('.local-filters').evaluate(el => {
  const input = el.querySelector('input')
  const action = el.querySelector('button')
  return { input: input.offsetWidth, height: action.offsetHeight,
    noWrap: getComputedStyle(action).whiteSpace === 'nowrap', outerOverflow: el.scrollWidth - el.clientWidth }
})
rec('窄视口打开详情后工具栏仍为单行', toolbar.input >= 132 && toolbar.height <= 30 && toolbar.noWrap && !toolbar.outerOverflow,
  JSON.stringify(toolbar))
await p.locator('.local-body .detail header button').click()
await p.setViewportSize({ width: 1600, height: 980 })
await p.locator('.asset').nth(0).locator('.pickbox').click()
await p.locator('.asset').nth(1).locator('.pickbox').click()
await p.waitForTimeout(400)
const bulk = await p.evaluate(() => ({
  bar: !!document.querySelector('.bulkstrip'),
  text: document.querySelector('.bulkstrip')?.innerText.replace(/\s+/g, ' ').trim() || '',
  picked: document.querySelectorAll('.asset.picked').length,
}))
rec('多选后出现批量操作条', bulk.bar && bulk.picked === 2, JSON.stringify(bulk))
if (SHOT) await p.screenshot({ path: SHOT + '/r22_local_multi.png' })
await p.getByRole('button', { name: '清除选择' }).click()
await p.waitForTimeout(300)
rec('可清除多选', (await p.locator('.asset.picked').count()) === 0, '')

// 4) 连点拉样图：旧请求延迟返回，面板不能被拉回旧资产
const ids = await p.evaluate(async () => {
  const r = await (await fetch('/api/assets')).json()
  return (r.items || []).slice(0, 2).map(a => a.id)
})
let delayed = false
await p.route('**/api/assets/*/samples/pull', async route => {
  delayed = true
  await new Promise(r => setTimeout(r, 1500))
  // 故意返回「第一个资产」的旧响应，模拟慢请求晚到
  await route.fulfill({ json: { ok: true, added: 0, asset: { id: ids[0], name: 'STALE-A', images: [] } } })
})
await p.locator('.asset').nth(0).click()
await p.waitForTimeout(400)
const titleA = await p.locator('.detail header b').first().textContent()
await p.getByRole('button', { name: /拉作者样图/ }).click()
await p.waitForTimeout(150)
await p.locator('.asset').nth(1).click()
await p.waitForTimeout(2200)
const after = await p.evaluate(() => ({
  title: document.querySelector('.detail header b')?.textContent || '',
  stale: (document.querySelector('.detail header b')?.textContent || '').includes('STALE-A'),
}))
rec('慢请求返回不会把面板拉回旧资产', delayed && !after.stale && after.title !== titleA,
  `A=${titleA} / 切换后=${after.title}`)
await p.unroute('**/api/assets/*/samples/pull')

rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))
await b.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

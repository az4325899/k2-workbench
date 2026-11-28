// RC1.6 模型资源中心专项：真实 API 数据 + 真实浏览器
// 运行：PLAYWRIGHT_BROWSERS_PATH=<pw-browsers> node tests/e2e/modelcenter.mjs
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const out = []
const rec = (n, ok, d = '') => { out.push({ n, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${d ? '  —  ' + d : ''}`) }

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } })
const errs = []
page.on('pageerror', e => errs.push(e.message))
page.on('response', r => { if (r.status() >= 500) errs.push('HTTP500 ' + r.url()) })

await page.goto(BASE + '/', { waitUntil: 'networkidle' })
await page.waitForTimeout(2500)
await page.evaluate(() => {
  const b = Array.from(document.querySelectorAll('nav.rail button')).find(x => (x.title || '').includes('模型资源中心'))
  b?.click()
})
await page.waitForTimeout(4000)

// 1) 四个分区
const tabs = await page.evaluate(() => Array.from(document.querySelectorAll('.tabs button')).map(b => b.textContent.trim()))
rec('四个分区：在线/本地/下载/收藏', ['在线探索', '本地资产', '下载管理', '模型收藏'].every(t => tabs.some(x => x.includes(t))), tabs.join('|'))

// 2) 在线卡片与真实封面
const cards = await page.evaluate(() => {
  const cs = Array.from(document.querySelectorAll('.civcard'))
  return { n: cs.length, imgs: cs.filter(c => c.querySelector('img')).length,
           first: cs[0] ? cs[0].querySelector('b')?.textContent : '' }
})
rec('在线模型卡片渲染（真实封面）', cards.n > 0 && cards.imgs > 0, JSON.stringify(cards))

// 3) 关键词搜索
const searched = await page.evaluate(async () => {
  const inp = document.querySelector('.filters input')
  inp.value = 'slider'
  inp.dispatchEvent(new Event('input', { bubbles: true }))
  const btn = Array.from(document.querySelectorAll('.filters button')).find(b => b.textContent.includes('搜索'))
  btn.click()
  await new Promise(r => setTimeout(r, 3500))
  return Array.from(document.querySelectorAll('.civcard b')).map(b => b.textContent).slice(0, 5)
})
rec('关键词搜索返回真实结果', searched.length > 0 && searched.some(t => /slider/i.test(t)), searched.join(' / '))

// 4) 排序切换
const sorted = await page.evaluate(async () => {
  const sels = Array.from(document.querySelectorAll('.filters select'))
  const sortSel = sels.find(s => Array.from(s.options).some(o => o.value === 'Newest'))
  sortSel.value = 'Newest'
  sortSel.dispatchEvent(new Event('change', { bubbles: true }))
  await new Promise(r => setTimeout(r, 3500))
  return document.querySelectorAll('.civcard').length
})
rec('排序切换后仍有结果', sorted > 0, `cards=${sorted}`)

// 5) 打开详情（版本/许可/样图）
await page.evaluate(() => document.querySelector('.civcard')?.click())
await page.waitForTimeout(3000)
const detail = await page.evaluate(() => {
  const d = document.querySelector('.detail')
  if (!d) return null
  return {
    title: d.querySelector('header b')?.textContent,
    versions: d.querySelectorAll('.ver select option').length,
    rows: Array.from(d.querySelectorAll('.kv div')).map(x => x.textContent.replace(/\s+/g, ' ').trim()),
    samples: d.querySelectorAll('.samples figure').length,
    hasLicense: d.innerText.includes('许可'),
    hasUnprovided: d.innerText.includes('未提供') || d.innerText.includes('作者未标注'),
  }
})
rec('详情面板：版本/许可/样图', !!detail && detail.versions > 0 && detail.hasLicense && detail.samples > 0,
  JSON.stringify(detail).slice(0, 200))

// 6) 下载按钮存在
const dlBtn = await page.evaluate(() => {
  const b = Array.from(document.querySelectorAll('.detail .acts button')).find(x => /下载|已安装/.test(x.textContent))
  return b ? b.textContent.trim() : ''
})
rec('下载入口按安装状态显示', /下载|已安装/.test(dlBtn), dlBtn)

await page.screenshot({ path: 'F:/workbuddy/2026-11-22-01-14-23/docs/shots/r16_online_detail.png' })

// 7) 本地资产 + 兼容徽标
await page.evaluate(() => Array.from(document.querySelectorAll('.tabs button')).find(b => b.textContent.includes('本地资产')).click())
await page.waitForTimeout(2500)
const local = await page.evaluate(() => {
  const cards = Array.from(document.querySelectorAll('.asset'))
  const badges = {}
  cards.forEach(c => { const t = c.querySelector('.tag')?.textContent?.trim(); if (t) badges[t] = (badges[t] || 0) + 1 })
  return { n: cards.length, badges, first: cards[0]?.querySelector('b')?.textContent }
})
rec('本地资产与实测兼容徽标', local.n > 0 && Object.keys(local.badges).length > 0, JSON.stringify(local))

// 8) 兼容筛选
const filt = await page.evaluate(async () => {
  const sel = document.querySelector('.filters select[aria-label="兼容状态"]')
  sel.value = 'usable'
  sel.dispatchEvent(new Event('change', { bubbles: true }))
  await new Promise(r => setTimeout(r, 800))
  return { cards: document.querySelectorAll('.asset').length,
           bad: Array.from(document.querySelectorAll('.asset .tag')).filter(t => /不兼容|部分/.test(t.textContent)).length }
})
rec('兼容筛选只留可用', filt.cards > 0 && filt.bad === 0, JSON.stringify(filt))
await page.screenshot({ path: 'F:/workbuddy/2026-11-22-01-14-23/docs/shots/r16_local_assets.png' })

// 9) 下载管理
await page.evaluate(() => Array.from(document.querySelectorAll('.tabs button')).find(b => b.textContent.includes('下载管理')).click())
await page.waitForTimeout(1200)
const dl = await page.evaluate(() => ({
  rows: document.querySelectorAll('.dlrow').length,
  empty: !!document.querySelector('.dlwrap .empty'),
  hasBar: !!document.querySelector('.bar2'),
}))
rec('下载管理列表可用', dl.rows > 0 || dl.empty, JSON.stringify(dl))
await page.screenshot({ path: 'F:/workbuddy/2026-11-22-01-14-23/docs/shots/r16_downloads.png' })

// 10) 设置：Key 已配置且不回显明文
await page.evaluate(() => {
  const b = Array.from(document.querySelectorAll('nav.rail button')).find(x => (x.title || '').includes('设置'))
  b?.click()
})
await page.waitForTimeout(1500)
const st = await page.evaluate(() => {
  const t = document.body.innerText
  const pw = document.querySelector('input[type=password]')
  return { hasSection: /civitai/i.test(t) && /模型中心/.test(t),
           title: (document.querySelector('.grp') ? '' : '') + (Array.from(document.querySelectorAll('.grp')).map(e => e.textContent).find(x => /civitai/i.test(x)) || ''),
           configured: t.includes('已配置'),
           keyValue: pw ? pw.value : 'NO_INPUT', textHas32: /[0-9a-f]{32}/.test(t) }
})
rec('设置里 Key 已配置且不回显', st.hasSection && st.configured && st.keyValue === '' && !st.textHas32, JSON.stringify(st))
const tested = await page.evaluate(async () => {
  const b = Array.from(document.querySelectorAll('button')).find(x => x.textContent.includes('测试连接'))
  b?.click()
  await new Promise(r => setTimeout(r, 4000))
  return document.body.innerText.match(/连接正常[^\n]*|失败：[^\n]*/) ? document.body.innerText.match(/连接正常[^\n]*|失败：[^\n]*/)[0] : ''
})
rec('连接测试返回真实结果', /连接正常|失败/.test(tested), tested)
await page.screenshot({ path: 'F:/workbuddy/2026-11-22-01-14-23/docs/shots/r16_settings.png' })

rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))
await browser.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

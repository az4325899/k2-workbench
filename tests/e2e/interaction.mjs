// RC1.5 专项浏览器回归：真实交互 + 真实接口，不依赖截图比对
// 运行：PLAYWRIGHT_BROWSERS_PATH=<pw-browsers> node tests/e2e/interaction.mjs
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const results = []
const rec = (name, ok, detail = '') => {
  results.push({ name, ok, detail })
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? '  —  ' + detail : ''}`)
}

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } })
const errors = []
page.on('pageerror', e => errors.push(e.message))
page.on('response', r => { if (r.status() >= 500) errors.push('HTTP500 ' + r.url()) })

await page.goto(BASE + '/', { waitUntil: 'networkidle' })
await page.waitForTimeout(2600)

// 1) 模型资源中心 → 本地资产：实测兼容徽标（RC1.6 起取代旧 LoRA 资产库）
await page.evaluate(() => {
  const b = Array.from(document.querySelectorAll('nav.rail button')).find(x => (x.title || '').includes('模型资源中心'))
  b?.click()
})
await page.waitForTimeout(3000)
await page.evaluate(() => {
  const t = Array.from(document.querySelectorAll('.tabs button')).find(x => x.textContent.includes('本地资产'))
  t?.click()
})
await page.waitForTimeout(2500)
const badges = await page.evaluate(() => {
  const all = Array.from(document.querySelectorAll('.asset .tag'))
  const tally = {}
  all.forEach(e => { const t = e.textContent.trim(); tally[t] = (tally[t] || 0) + 1 })
  return { total: all.length, tally }
})
rec('本地资产显示实测兼容徽标', badges.total > 0, JSON.stringify(badges.tally))

// 2) 兼容筛选
const onlyCompat = await page.evaluate(async () => {
  const sel = document.querySelector('.filters select[aria-label="兼容状态"]')
  if (!sel) return null
  sel.value = 'usable'
  sel.dispatchEvent(new Event('change', { bubbles: true }))
  await new Promise(r => setTimeout(r, 700))
  return { cards: document.querySelectorAll('.asset').length,
           nonCompat: Array.from(document.querySelectorAll('.asset .tag')).filter(t => /不兼容|部分/.test(t.textContent)).length }
})
if (onlyCompat) rec('只看可用兼容过滤生效', onlyCompat.nonCompat === 0 && onlyCompat.cards > 0, JSON.stringify(onlyCompat))
await page.screenshot({ path: 'F:/workbuddy/2026-11-22-01-14-23/docs/shots/r16_local_assets.png' })

// 3) 回到工作台：二段步数 < 4 出现警告
await page.evaluate(() => {
  const b = document.querySelector('nav.rail button')
  b?.click()
})
await page.waitForTimeout(1600)
const written = await page.evaluate(async () => {
  const boot = await fetch('/api/bootstrap').then(r => r.json())
  const out = []
  for (const b of (boot.batches || [])) {
    for (const [k, v] of [['up', 1.5], ['upSteps', 1]]) {
      out.push(await fetch('/api/param', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: k, value: v, scope: 'batch', batch: b.id }),
      }).then(x => x.json()).catch(e => ({ error: String(e) })))
    }
  }
  return { batches: (boot.batches || []).length, last: out[out.length - 1] }
})
await page.reload({ waitUntil: 'networkidle' })
await page.waitForTimeout(4200)
await page.evaluate(() => {
  const b = Array.from(document.querySelectorAll('nav.rail button'))
    .find(x => (x.title || '').includes('创作工作台'))
  b?.click()
})
await page.waitForTimeout(2000)
const warn = await page.evaluate(() => {
  const hits = Array.from(document.querySelectorAll('.hint'))
    .filter(e => (e.textContent || '').includes('网格纹'))
  const ins = !!document.querySelector('aside.insp')
  return { has: hits.length > 0, count: hits.length, inspector: ins,
           sample: hits[0] ? hits[0].textContent.trim().slice(0, 36) : '' }
})
rec('二段步数过低给出画质警告', warn.has, JSON.stringify(written).slice(0, 80))
await page.screenshot({ path: 'F:/workbuddy/2026-11-22-01-14-23/docs/shots/r15_upsteps_warn.png' })

// 4) 二阶步数 1 → 冻结阶段被拒（compose 走同一条 freeze 路径）
const runRejected = await page.evaluate(async () => {
  const boot = await fetch('/api/bootstrap').then(r => r.json())
  const bid = boot.batches[0]?.id
  if (!bid) return { skipped: true }
  for (const [k, v] of [['up', 2], ['upSteps', 1]]) {
    await fetch('/api/param', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: k, value: v, scope: 'batch', batch: bid }) })
  }
  const r = await fetch('/api/compose', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ batch: bid, prompt: 'guard test ' + Date.now(), count: 1, start: false }),
  }).then(async x => ({ status: x.status, body: await x.json().catch(() => ({})) }))
  return { bid, ...r }
})
rec('二段 1 步在建任务时被拒绝', runRejected.status === 400
  && String(runRejected.body?.detail || runRejected.body?.error || '').includes('二阶段'),
  JSON.stringify(runRejected).slice(0, 160))

// 5) 恢复合理值
await page.evaluate(async () => {
  const boot = await fetch('/api/bootstrap').then(r => r.json())
  for (const b of (boot.batches || [])) {
    for (const [k, v] of [['upSteps', 8], ['up', 1]]) {
      await fetch('/api/param', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: k, value: v, scope: 'batch', batch: b.id }) })
    }
  }
})

// 6) 常驻编辑器：作用域传递
const composeScope = await page.evaluate(async () => {
  const boot = await fetch('/api/bootstrap').then(r => r.json())
  const bid = boot.batches[0]?.id
  const r = await fetch('/api/compose', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ batch: bid, prompt: 'scope test ' + Date.now(), count: 1, start: false, scope: 'batch' }),
  }).then(async x => ({ status: x.status, body: await x.json() }))
  return r
})
rec('即时生成返回冻结计数', composeScope.status === 200 && (composeScope.body?.frozen ?? 0) >= 1,
  JSON.stringify(composeScope.body).slice(0, 120))

// 7) 工作流应用：无法校验时 409
const wfBlocked = await page.evaluate(async () => {
  const r = await fetch('/api/workflow/apply', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ params: { unet: 'definitely_missing.safetensors' }, scope: 'global' }),
  }).then(async x => ({ status: x.status, body: await x.text() }))
  return r
})
rec('缺失模型被 409 阻断', wfBlocked.status === 409, wfBlocked.body.slice(0, 100))

// 8) 作品详情：原始提示词不被任务字段污染
const detailCheck = await page.evaluate(async () => {
  const r = await fetch('/api/images?batch=0&scope=all&limit=1').then(x => x.json())
  const id = r.items?.[0]?.id
  if (!id) return { skipped: true }
  const d = await fetch('/api/image/detail?id=' + id).then(x => x.json())
  return { ok: !!d.prompts, raw: (d.prompts?.raw || '').slice(0, 40), neg: (d.prompts?.negative || '').slice(0, 30) }
})
rec('作品详情返回完整提示词字段', detailCheck.skipped || !!detailCheck.ok, JSON.stringify(detailCheck).slice(0, 120))

// 9) 断点续跑默认关闭
const skip = await page.evaluate(() => fetch('/api/skip-existing').then(r => r.json()))
rec('断点续跑默认关闭', skip.enabled === false, JSON.stringify(skip))

rec('页面无 JS 错误 / 5xx', errors.length === 0, errors.slice(0, 3).join(' | '))
await browser.close()

const failed = results.filter(r => !r.ok)
console.log(`\n${results.length - failed.length}/${results.length} passed`)
process.exit(failed.length ? 1 : 0)

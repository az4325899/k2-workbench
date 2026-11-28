// 全链路：AI 服务配置 → 模拟生成 → 结构化预览 → 冻结入队
// 模拟服务见 tests/e2e/mock_openai.py，明确不是真实付费 API。
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8790'
const SHOT = 'F:/workbuddy/2026-11-22-01-14-23/docs/shots'
const out = []
const rec = (n, ok, d = '') => { out.push({ n, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${d ? '  —  ' + d : ''}`) }

const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1600, height: 980 } })
const errs = []
p.on('pageerror', e => errs.push(e.message))
p.on('response', r => { if (r.status() >= 500) errs.push('HTTP500 ' + r.url()) })
await p.goto(BASE + '/', { waitUntil: 'networkidle' })
await p.waitForTimeout(1200)

await p.getByRole('button', { name: 'AI 灵感抽卡' }).click()
await p.waitForSelector('.panel')
await p.waitForTimeout(900)

// 1) 先抽标签（给 AI 作为创作方向）
await p.getByRole('button', { name: '标签抽卡' }).click()
await p.waitForTimeout(600)
await p.evaluate(() => {
  const cats = Array.from(document.querySelectorAll('.cat')).slice(1)
  for (const i of [0, 2]) {
    const btn = Array.from(cats[i].querySelectorAll('.m')).find(b => b.textContent.trim() === '随机')
    btn?.click()
  }
})
await p.getByRole('button', { name: '抽卡', exact: true }).click()
await p.waitForTimeout(900)
const nPicks = await p.locator('.prow').count()
rec('抽卡为 AI 提供标签方向', nPicks > 0, `picks=${nPicks}`)

// 2) 配置 AI 服务（指向本地模拟服务）
await p.getByRole('button', { name: 'AI 创作' }).click()
await p.waitForTimeout(400)
await p.getByRole('button', { name: '配置' }).click()
await p.waitForTimeout(300)
const pf = p.locator('.pform')
await pf.locator('input').nth(0).fill('模拟验收服务')
await pf.locator('input').nth(1).fill('http://127.0.0.1:8799/v1')
await pf.locator('input').nth(2).fill('mock-krea-writer')
await pf.locator('input').nth(3).fill('sk-mock-not-a-real-key')
await p.getByRole('button', { name: '保存', exact: true }).click()
await p.waitForTimeout(1200)
const savedProfile = await p.evaluate(() => document.querySelector('.aibar select')?.options.length || 0)
rec('AI 服务保存后出现在选择器', savedProfile >= 1, `options=${savedProfile}`)

// 3) 连接测试（打到本地 mock），读真实响应而不是页面提示
const [testResp] = await Promise.all([
  p.waitForResponse(r => r.url().endsWith('/test') && r.request().method() === 'POST', { timeout: 15000 }),
  p.getByRole('button', { name: '测试连接' }).click(),
])
const st = testResp.status()
const tjText = await testResp.text()
let tj = {}
try { tj = JSON.parse(tjText) } catch { tj = {} }
rec('连接测试返回真实结果', st === 200 && (tj.models_count || 0) >= 2,
  `status=${st} models=${tj.models_count} body=${tjText.slice(0, 80)}`)

// 4) 生成 5 条
await p.locator('.aibar select').nth(2).selectOption('5')
await p.getByRole('button', { name: 'AI 生成' }).click()
await p.waitForTimeout(3000)
const gen = await p.evaluate(() => ({
  items: document.querySelectorAll('.items > .item').length,
  ok: document.querySelectorAll('.items > .item:not(.bad)').length,
  first: document.querySelector('.items > .item .prompt')?.textContent?.slice(0, 80) || '',
  bad: document.querySelector('.item.bad .warn')?.textContent || '',
}))
rec('AI 返回结构化条目（模拟服务）', gen.items >= 5 && gen.ok >= 5, JSON.stringify(gen).slice(0, 180))
await p.screenshot({ path: SHOT + '/r18_ai_results.png' })

// 5) 预览入队：必须显示 seed / 尺寸 / LoRA
await p.getByRole('button', { name: '预览入队' }).click()
await p.waitForTimeout(2000)
const pv = await p.evaluate(() => ({
  rows: document.querySelectorAll('.pv').length,
  text: Array.from(document.querySelectorAll('.pv')).slice(0, 2).map(x => x.innerText.replace(/\s+/g, ' ')),
  err: document.querySelector('.side .warn')?.textContent || '',
}))
rec('入队前冻结预览含 seed 与尺寸', pv.rows >= 5 && /seed \d+/.test(pv.text[0] || ''), pv.text[0]?.slice(0, 90) + (pv.err ? ' ERR:' + pv.err : ''))
await p.screenshot({ path: SHOT + '/r18_queue_preview.png' })

// 目标批次以服务端当前批次为准（工作台会记住上次批次）
const curBatch = await p.evaluate(async () => (await (await fetch('/api/bootstrap')).json()).batches[0].id)
const before = await p.evaluate(async (b) => (await (await fetch('/api/tasks?batch=' + b)).json()).total, curBatch)
await p.getByRole('button', { name: '加入批次', exact: true }).click()
await p.waitForTimeout(1800)
const after = await p.evaluate(async (b) => (await (await fetch('/api/tasks?batch=' + b)).json()).total, curBatch)
rec('确认入队写入真实任务（不重抽）', after - before === pv.rows, `${before} → ${after}`)

rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))
await b.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

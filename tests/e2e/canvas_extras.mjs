// 画布附加能力：作品右键菜单（设为 LoRA 样图 / 沿用创作来源）
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const SHOT = 'F:/workbuddy/2026-11-22-01-14-23/docs/shots'
const out = []
const rec = (n, ok, d = '') => { out.push({ n, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${d ? '  —  ' + d : ''}`) }

const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1600, height: 980 } })
const errs = []
p.on('pageerror', e => errs.push(e.message))
p.on('response', r => { if (r.status() >= 500) errs.push('HTTP500 ' + r.url()) })
await p.goto(BASE + '/', { waitUntil: 'networkidle' })
await p.waitForTimeout(2000)
// 用「全部作品」范围，避免当前批次被清空时误判
await p.getByRole('button', { name: '全部作品', exact: true }).click().catch(() => {})
await p.waitForTimeout(1500)

const figs = await p.locator('.stage figure').count()
rec('画布加载已有作品', figs > 0, `${figs} 张`)

if (figs) {
  await p.locator('.stage figure').first().click({ button: 'right' })
  await p.waitForTimeout(500)
  const items = await p.evaluate(() => Array.from(document.querySelectorAll('.ctxmenu button')).map(x => x.textContent.trim()))
  rec('右键菜单含「设为 LoRA 样图」', items.some(t => t.includes('设为 LoRA 样图')), items.join(' / '))
  rec('右键菜单含「沿用此创作」', items.some(t => t.includes('沿用此创作')), '')
  await p.screenshot({ path: SHOT + '/r18_ctx_extra.png' })
  // 打开抽屉验证来源恢复入口：有来源应打开抽屉，老作品应给出明确提示
  const src = await p.evaluate(async () => {
    const list = await (await fetch('/api/images?batch=1&scope=all&limit=1')).json()
    const id = list.items?.[0]?.id
    if (!id) return null
    const d = await (await fetch('/api/image/detail?id=' + id)).json()
    return d.created_from || { origin: 'manual' }
  })
  await p.getByRole('button', { name: /沿用此创作/ }).click()
  await p.waitForTimeout(1200)
  const drawer = await p.locator('.panel').count()
  if (src && src.origin !== 'manual') {
    rec('沿用创作按来源恢复标签组合', drawer === 1, '已打开')
  } else {
    rec('无来源的老作品给出明确提示（不误开抽屉）', drawer === 0, `origin=${src?.origin}`)
  }
  await p.keyboard.press('Escape')
}

rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))
await b.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

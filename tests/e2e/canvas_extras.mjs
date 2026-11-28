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

// 密度滑块必须真正改变列宽/列数（默认「自动」布局也要生效）
const setDensity = async (v) => {
  await p.evaluate((val) => {
    const i = document.querySelector('.den input')
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(i, String(val))
    i.dispatchEvent(new Event('input', { bubbles: true }))
  }, v)
  await p.waitForTimeout(500)
  return p.evaluate(() => {
    const st = document.querySelector('.stage')
    const fig = st.querySelector('figure')
    const grid = st.querySelector('.grid')
    return {
      w: fig ? Math.round(fig.getBoundingClientRect().width) : 0,
      cols: grid ? getComputedStyle(grid).gridTemplateColumns.split(' ').length : 0,
      overflow: st.scrollWidth - st.clientWidth,
    }
  })
}
const dense = await setDensity(150)
const loose = await setDensity(340)
rec('密度滑块改变列宽（150px→340px）', dense.w > 0 && loose.w > dense.w * 1.4,
  `${dense.w}px(${dense.cols}列) → ${loose.w}px(${loose.cols}列)`)
rec('密度变化不产生横向溢出', dense.overflow === 0 && loose.overflow === 0,
  `overflow ${dense.overflow}/${loose.overflow}`)
await setDensity(210)

rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))
await b.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

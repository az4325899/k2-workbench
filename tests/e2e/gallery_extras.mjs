// 作品画廊专项：右键菜单 / 密度与列数 / 详情快照 / 裁剪切换 / 键盘安全
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const SHOT = process.env.SHOT_DIR || ''
const out = []
const rec = (n, ok, d = '') => { out.push({ n, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${d ? '  —  ' + d : ''}`) }

const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1600, height: 980 } })
const errs = []
p.on('pageerror', e => errs.push(e.message))
p.on('response', r => { if (r.status() >= 500) errs.push('HTTP500 ' + r.url()) })

await p.goto(BASE + '/', { waitUntil: 'networkidle' })
await p.waitForTimeout(1500)
await p.locator('nav.rail .items button').nth(1).click()
await p.waitForTimeout(1600)

// 1) 全部批次能看到完整历史
await p.getByRole('combobox', { name: '批次' }).selectOption('0')
await p.waitForTimeout(1200)
const all = await p.locator('.gal .card').count()
rec('全部批次浏览完整历史', all > 6, `${all} 张`)

// 2) 密度（尺寸/间距）与列数
const setRange = async (label, v) => {
  await p.evaluate(([lab, val]) => {
    const el = Array.from(document.querySelectorAll('.gbar .rng')).find(x => x.textContent.includes(lab))
    const inp = el.querySelector('input')
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(inp, String(val))
    inp.dispatchEvent(new Event('input', { bubbles: true }))
  }, [label, v])
  await p.waitForTimeout(500)
}
const cardW = async () => p.locator('.gal .card').first().evaluate(e => Math.round(e.getBoundingClientRect().width))
const w0 = await cardW()
await setRange('尺寸', 420)
const w1 = await cardW()
rec('缩略图尺寸可调', w1 > w0 * 1.4, `${w0}px → ${w1}px`)
await p.getByRole('combobox', { name: '列数' }).selectOption('3')
await p.waitForTimeout(600)
const cols3 = await p.locator('.gal .grid').evaluate(e => getComputedStyle(e).gridTemplateColumns.split(' ').length)
await p.getByRole('combobox', { name: '列数' }).selectOption('5')
await p.waitForTimeout(600)
const cols5 = await p.locator('.gal .grid').evaluate(e => getComputedStyle(e).gridTemplateColumns.split(' ').length)
rec('显示列数可控', cols3 === 3 && cols5 === 5, `${cols3} → ${cols5}`)
await p.getByRole('combobox', { name: '列数' }).selectOption('0')
await p.waitForTimeout(400)

// 3) 原始比例 / 统一裁切
const ratio = async () => p.locator('.gal .card').first().evaluate(e => {
  const img = e.querySelector('img'); const r = img.getBoundingClientRect()
  return Math.round(r.width / r.height * 100) / 100
})
const raw = await ratio()
await p.getByRole('button', { name: /原始比例|统一比例裁切/ }).click()
await p.waitForTimeout(500)
const cropped = await ratio()
rec('可在原始比例与统一裁切间切换', Math.abs(cropped - 0.75) < 0.03 || Math.abs(raw - 0.75) < 0.03,
  `原始 ${raw} / 裁切 ${cropped}`)
await p.getByRole('button', { name: /原始比例|统一比例裁切/ }).click()
await p.waitForTimeout(400)

// 4) 右键菜单
const box = await p.locator('.gal .card').first().boundingBox()
await p.locator('.gal .card').first().click({ button: 'right', position: { x: box.width / 2, y: box.height / 2 } })
await p.waitForTimeout(400)
const menu = await p.locator('.ctxmenu button').evaluateAll(els => els.map(e => e.textContent.trim()))
rec('右键菜单包含样图/复用/删除等操作', menu.length >= 6 && menu.some(t => t.includes('样图')) && menu.some(t => t.includes('打开文件')),
  menu.join('|'))

// 5) 详情快照（真实历史参数，不是当前配置）
await p.locator('.ctxmenu button').filter({ hasText: '复用配置' }).click()
await p.waitForTimeout(500)
const reuseBtns = await p.locator('.reuse button').count()
rec('复用菜单提供分级复用与原/新 Seed', reuseBtns >= 6, `${reuseBtns} 个入口`)
await p.locator('.dlg .ghost').last().click()
await p.waitForTimeout(300)
const det = await p.evaluate(() => ({
  sections: document.querySelectorAll('.gdetail section').length,
  prompt: (document.querySelector('.gdetail .prompt')?.textContent || '').trim().length,
  loras: document.querySelectorAll('.gdetail .lrow2').length,
}))
rec('详情显示历史快照', det.sections >= 3 && det.prompt > 10, JSON.stringify(det))

// 6) 键盘不干扰输入
const inp = p.locator('.gfilter input[aria-label="搜索提示词"]')
await inp.fill('wall')
await p.keyboard.press('4')
await p.waitForTimeout(250)
const typed = await inp.inputValue()
await inp.fill('')
await p.waitForTimeout(600)
rec('数字键不劫持输入框', typed === 'wall4', typed)

if (SHOT) await p.screenshot({ path: SHOT + '/r24_gallery_extras.png' })
rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))
await b.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

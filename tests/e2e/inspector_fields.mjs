// 检查器字段可见性回归：下拉必须显示选中值、LoRA 缩略图必须能加载
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const SHOT = 'F:/workbuddy/2026-11-22-01-14-23/docs/shots'
const out = []
const rec = (n, ok, d = '') => { out.push({ n, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${d ? '  —  ' + d : ''}`) }

const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1500, height: 950 }, deviceScaleFactor: 2 })
const errs = []
p.on('pageerror', e => errs.push(e.message))
p.on('response', r => { if (r.status() >= 500) errs.push('HTTP500 ' + r.url()) })
await p.goto(BASE + '/', { waitUntil: 'networkidle' })
await p.waitForTimeout(2500)

// 1) 四个核心下拉：文字非空、高度不被裁、左对齐
const sels = await p.evaluate(() => Array.from(document.querySelectorAll('.ss')).map(ss => {
  const sp = ss.querySelector('.ell')
  const btn = ss.querySelector('button')
  if (!sp) return null
  const cs = getComputedStyle(sp)
  return {
    text: (sp.textContent || '').trim(),
    h: Math.round(sp.getBoundingClientRect().height),
    fs: parseFloat(cs.fontSize),
    align: getComputedStyle(btn).textAlign,
  }
}).filter(Boolean))
const core4 = sels.slice(0, 3) // UNET / CLIP / VAE
rec('模型下拉显示选中值', core4.length >= 3 && core4.every(s => s.text.length > 3), JSON.stringify(core4.map(s => s.text)))
rec('文字未被裁成一条缝', core4.every(s => s.h >= s.fs * 1.4), JSON.stringify(core4.map(s => s.h)))
rec('下拉文字左对齐', core4.every(s => s.align === 'left'), core4.map(s => s.align).join('/'))
const sampler = sels.slice(3)
rec('采样器/调度器显示选中值', sampler.length >= 2 && sampler.every(s => s.text.length > 2),
  sampler.map(s => s.text).join(' / '))

// 2) LoRA 缩略图
await p.getByRole('button', { name: '固定', exact: true }).click().catch(() => {})
await p.waitForTimeout(1500)
const thumbs = await p.evaluate(() => Array.from(document.querySelectorAll('.lrow img.thumb')).map(im => ({
  src: im.getAttribute('src') || '', w: im.naturalWidth, done: im.complete })))
rec('LoRA 缩略图已加载（非裂图）', thumbs.length > 0 && thumbs.every(t => t.done && t.w > 0),
  `${thumbs.length} 张，宽 ${thumbs.map(t => t.w).join(',')}`)

// 3) 打开下拉能选到东西（不改变配置：选回当前值）
const before = await p.evaluate(() => document.querySelectorAll('.ss')[0].querySelector('.ell').textContent.trim())
await p.locator('.ss button').first().click()
await p.waitForTimeout(500)
const popup = await p.evaluate(() => ({
  open: !!document.querySelector('.ss .pop'),
  opts: document.querySelectorAll('.ss .pop .opt').length,
  search: !!document.querySelector('.ss .pop input.search'),
}))
rec('下拉可搜索且选项已载入', popup.open && popup.opts > 0 && popup.search, JSON.stringify(popup))
await p.keyboard.press('Escape')

await p.screenshot({ path: SHOT + '/r20_inspector_verify.png', clip: { x: 1160, y: 90, width: 340, height: 620 } })
rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))

await b.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

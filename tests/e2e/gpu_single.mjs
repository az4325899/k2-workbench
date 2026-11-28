// 单张真实 GPU 验收：标签抽卡 → 填入编辑器 → 生成 → 预览帧 → 落盘元数据
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const SHOT = 'F:/workbuddy/2026-11-22-01-14-23/docs/shots'
const out = []
const rec = (n, ok, d = '') => { out.push({ n, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${d ? '  —  ' + d : ''}`) }

const b = await chromium.launch()
const p = await b.newPage({ viewport: { width: 1500, height: 950 } })
const errs = []
p.on('pageerror', e => errs.push(e.message))
p.on('response', r => { if (r.status() >= 500) errs.push('HTTP500 ' + r.url()) })
await p.goto(BASE + '/', { waitUntil: 'networkidle' })
await p.waitForTimeout(2500)

const onBatch = await p.evaluate(() => document.body.innerText.includes('RC1.6 验收'))
rec('已定位到验收批次', onBatch, onBatch ? '' : '批次列表里没有该名称')

// 抽卡并填入编辑器
await p.getByRole('button', { name: 'AI 灵感抽卡' }).click()
await p.waitForSelector('.panel')
await p.waitForTimeout(900)
await p.getByRole('button', { name: '标签抽卡' }).click()
await p.waitForTimeout(500)
await p.evaluate(() => {
  const cats = Array.from(document.querySelectorAll('.cat')).slice(1)
  for (const i of [0, 3]) {
    const btn = Array.from(cats[i].querySelectorAll('.m')).find(x => x.textContent.trim() === '随机')
    btn?.click()
  }
})
await p.getByRole('button', { name: '抽卡', exact: true }).click()
await p.waitForTimeout(900)
const picks = await p.locator('.prow').count()
rec('抽卡得到标签组合', picks > 0, `picks=${picks}`)
await p.getByRole('button', { name: '把抽到的标签填入编辑器' }).click()
await p.waitForTimeout(800)
const prompt = await p.evaluate(() => document.querySelector('.composer textarea')?.value || document.querySelector('textarea')?.value || '')
rec('提示词已填入常驻编辑器', prompt.length > 20, prompt.slice(0, 70))

// 记录提交前的任务数
const before = await p.evaluate(async () => (await (await fetch('/api/tasks?batch=24')).json()).total)

// 生成
await p.getByRole('button', { name: '立即生成' }).click()
await p.waitForTimeout(1500)

// 监测预览帧
let sawPreview = false, previewOk = false, previewSrc = ''
let stepSeen = ''
const t0 = Date.now()
while (Date.now() - t0 < 120000) {
  const snap = await p.evaluate(() => {
    const img = document.querySelector('.finder img.pv')
    const hud = document.querySelector('.finder .hud .mono')?.textContent || ''
    return { has: !!img, src: img?.getAttribute('src') || '', w: img?.naturalWidth || 0, hud }
  })
  if (snap.has) { sawPreview = true; previewSrc = snap.src; if (snap.w > 0) previewOk = true }
  if (snap.hud) stepSeen = snap.hud
  if (sawPreview && previewOk) break
  const st = await p.evaluate(async () => (await (await fetch('/api/state?batch=24')).json()))
  if (st.mode === 'idle' && st.done + st.fail > 0) break
  await p.waitForTimeout(400)
}
rec('生成期间出现预览帧', sawPreview, sawPreview ? previewSrc.slice(0, 40) : '未出现')
rec('预览帧可被浏览器解码显示', previewOk, previewOk ? 'naturalWidth>0' : '图片不可解码（签名不符）')
if (stepSeen) console.log('   HUD:', stepSeen)
await p.screenshot({ path: SHOT + '/r19_generating.png' })

// 等待完成
let st = null
for (let i = 0; i < 90; i++) {
  st = await p.evaluate(async () => (await (await fetch('/api/state?batch=24')).json()))
  if (st.mode === 'idle' && st.running === 0) break
  await p.waitForTimeout(1000)
}
await p.waitForTimeout(1500)
const after = await p.evaluate(async () => (await (await fetch('/api/tasks?batch=24')).json()).total)
const imgs = await p.evaluate(async () => (await (await fetch('/api/images?batch=24&scope=batch&limit=5')).json()))
rec('任务完成并落盘', after > before && (imgs.items || []).length > 0,
  `tasks ${before}→${after}, images=${(imgs.items || []).length}, done=${st.done} fail=${st.fail}`)

let detail = null
if ((imgs.items || []).length) {
  const id = imgs.items[0].id
  detail = await p.evaluate(async (iid) => (await (await fetch('/api/image/detail?id=' + iid)).json()), id)
  rec('作品详情记录创作来源', detail.created_from?.origin === 'tags',
    JSON.stringify(detail.created_from || {}).slice(0, 100))
  rec('实际尺寸与冻结尺寸一致', detail.image.w === detail.params.fw && detail.image.h === detail.params.fh,
    `${detail.image.w}×${detail.image.h} vs ${detail.params.fw}×${detail.params.fh}`)
  rec('LoRA 与工作流可追溯', (detail.loras || []).length > 0 && Object.keys(detail.workflow || {}).length > 5,
    `loras=${(detail.loras || []).length}, nodes=${Object.keys(detail.workflow || {}).length}`)
}
await p.screenshot({ path: SHOT + '/r19_generated.png' })
rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))

await b.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
console.log('DETAIL', JSON.stringify({ imageId: detail?.image?.id, seed: detail?.image?.seed,
  lora: (detail?.loras || []).map(l => `${l.name}@${l.weight}`), created: detail?.created_from }))
process.exit(bad.length ? 1 : 0)

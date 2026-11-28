// RC1.6 创作抽屉真实浏览器验收（真实标签库、真实抽卡、真实配方）
// 运行：PLAYWRIGHT_BROWSERS_PATH=... node tests/e2e/creative.mjs
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const SHOT = 'F:/workbuddy/2026-11-22-01-14-23/docs/shots'
const out = []
const rec = (n, ok, d = '') => { out.push({ n, ok }); console.log(`${ok ? 'PASS' : 'FAIL'}  ${n}${d ? '  —  ' + d : ''}`) }

const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1600, height: 980 } })
const errs = []
page.on('pageerror', e => errs.push(e.message))
page.on('response', r => { if (r.status() >= 500) errs.push('HTTP500 ' + r.url()) })

await page.goto(BASE + '/', { waitUntil: 'networkidle' })
await page.waitForTimeout(1500)

// 1) 从常驻编辑器打开创作抽屉
await page.getByRole('button', { name: 'AI 灵感抽卡' }).click()
await page.waitForSelector('.panel', { timeout: 5000 })
await page.waitForTimeout(800)
await page.getByRole('button', { name: '标签抽卡' }).click()
await page.waitForTimeout(1200)
const opened = await page.evaluate(() => ({
  tabs: Array.from(document.querySelectorAll('.tabs button')).map(b => b.textContent.trim()),
  cats: document.querySelectorAll('.cat').length,
  chips: document.querySelectorAll('.chip').length,
}))
rec('抽屉打开且标签库已加载', opened.cats >= 11 && opened.chips >= 5, JSON.stringify(opened))
await page.screenshot({ path: SHOT + '/r18_drawer_tags.png' })

// 2) 四态循环
const chip = page.locator('.chip').first()
const states = []
for (let i = 0; i < 4; i++) {
  await chip.click()
  states.push(await chip.getAttribute('class'))
}
rec('标签四态循环（选中→锁定→排除→未选）',
  states[0].includes('sel') && states[1].includes('lock') && states[2].includes('exc') && !/sel|lock|exc/.test(states[3]),
  states.join(' | '))

// 3) 选一个标签并锁定，再随机抽两个分类
await chip.click()            // sel
await chip.click()            // lock
const lockedName = (await chip.locator('span').first().textContent()).trim()
await page.evaluate(() => {
  const cats = Array.from(document.querySelectorAll('.cat')).slice(1)
  for (const i of [0, 2]) {
    const btn = Array.from(cats[i].querySelectorAll('.m')).find(b => b.textContent.trim() === '随机')
    btn?.click()
  }
})
await page.getByRole('button', { name: '抽卡', exact: true }).click()
await page.waitForTimeout(1200)
const draw1 = await page.evaluate(() => ({
  picks: Array.from(document.querySelectorAll('.prow .cn')).map(x => x.textContent.replace('锁', '').trim()),
  seed: document.querySelector('.ph .mono.dim')?.textContent || '',
  input: (document.querySelector(".side input.mono") || {}).value || '',
  warn: document.querySelector('.warn')?.textContent || '',
}))
rec('抽卡返回真实标签组合', draw1.picks.length >= 1, `picks=${draw1.picks.length} ${draw1.seed}`)
rec('随机种子被真实记录', +draw1.input > 0, `seed=${draw1.input}`)
rec('锁定标签出现在结果中', draw1.picks.includes(lockedName), `locked=${lockedName}`)
await page.screenshot({ path: SHOT + '/r18_draw_result.png' })

// 4) 全部重抽 5 次：锁定标签必须不变，且每次种子都要换
let stable = true
const seeds = new Set()
for (let i = 0; i < 5; i++) {
  await page.getByRole('button', { name: '全部重抽' }).click()
  await page.waitForTimeout(800)
  const st = await page.evaluate(() => ({
    picks: Array.from(document.querySelectorAll('.prow .cn')).map(x => x.textContent.replace('锁', '').trim()),
    input: (document.querySelector(".side input.mono") || {}).value || '',
  }))
  seeds.add(st.input)
  if (!st.picks.includes(lockedName)) { stable = false; break }
}
rec('5 次重抽锁定标签保持不变', stable, lockedName)
rec('全部重抽每次都换新种子', seeds.size >= 4, `${seeds.size} 个不同种子`)

// 5) 把抽到的标签填入编辑器（不调用 AI）
const beforePrompt = await page.evaluate(() => (document.querySelector('.composer textarea') || document.querySelector('textarea'))?.value || '')
await page.getByRole('button', { name: '把抽到的标签填入编辑器' }).click()
await page.waitForTimeout(800)
const afterPrompt = await page.evaluate(() => (document.querySelector('.composer textarea') || document.querySelector('textarea'))?.value || '')
rec('标签可直接填入常驻编辑器（离线可用）', afterPrompt.length > 10 && afterPrompt !== beforePrompt, afterPrompt.slice(0, 60))
await page.screenshot({ path: SHOT + '/r18_filled_composer.png' })

// 6) AI 页：配置表单可打开、密钥为密码框（填入编辑器后抽屉会自动收起，需要重新打开）
await page.getByRole('button', { name: 'AI 灵感抽卡' }).click()
await page.waitForSelector('.panel')
await page.waitForTimeout(600)
await page.getByRole('button', { name: 'AI 创作' }).click()
await page.waitForTimeout(600)
await page.getByRole('button', { name: '配置' }).click()
await page.waitForTimeout(400)
const aiForm = await page.evaluate(() => ({
  fields: document.querySelectorAll('.pform input, .pform textarea, .pform select').length,
  pw: !!document.querySelector('.pform input[type=password]'),
  modes: Array.from(document.querySelectorAll('.aibar select')[1]?.options || []).map(o => o.textContent),
}))
rec('AI 配置表单与模式齐全', aiForm.fields >= 8 && aiForm.pw && aiForm.modes.length >= 6, JSON.stringify(aiForm))
await page.screenshot({ path: SHOT + '/r18_ai_panel.png' })

// 7) 配方保存与载入
await page.getByRole('button', { name: '配方', exact: true }).click()
await page.waitForTimeout(500)
const rname = '自动化验收配方 ' + Date.now()
await page.fill('.main .bar input', rname)
await page.getByRole('button', { name: '保存当前为配方' }).click()
await page.waitForTimeout(1200)
const saved = await page.evaluate(n => Array.from(document.querySelectorAll('.item .ih b')).some(x => x.textContent.trim() === n), rname)
rec('配方保存并出现在列表', saved, rname)
await page.screenshot({ path: SHOT + '/r18_recipe.png' })

// 8) 关闭抽屉，确认无 JS 报错
await page.keyboard.press('Escape')
await page.evaluate(() => document.querySelector('.mask')?.dispatchEvent(new MouseEvent('click', { bubbles: true })))
await page.waitForTimeout(500)
rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))

await browser.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

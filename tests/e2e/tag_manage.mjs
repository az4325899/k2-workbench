// 标签管理：新建 / 改名 / 删除，全部走真实接口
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
await p.waitForTimeout(700)
await p.getByRole('button', { name: '标签抽卡' }).click()
await p.waitForTimeout(600)

const before = await p.locator('.chip').count()
await p.getByRole('button', { name: '管理标签' }).click()
await p.waitForTimeout(400)
const hasBox = await p.locator('.editbox').count()
rec('管理模式先不显示空表单（点选后才出现）', hasBox === 0, '')

// 新建标签
await p.getByRole('button', { name: /新建标签/ }).click()
await p.waitForTimeout(300)
const name = '验收标签' + Date.now().toString().slice(-5)
await p.locator('.editbox input').nth(0).fill(name)
await p.locator('.editbox input').nth(1).fill('acceptance probe tag')
await p.locator('.editbox input').nth(2).fill('a precise probe phrase for acceptance testing')
await p.getByRole('button', { name: '保存', exact: true }).click()
await p.waitForTimeout(1500)
const after = await p.locator('.chip').count()
const chipTexts = await p.evaluate(() => Array.from(document.querySelectorAll('.chip span')).map(x => x.textContent.trim()))
rec('新建标签真实写入并刷新列表', after === before + 1 && chipTexts.includes(name), `${before} → ${after}`)

// 改名
const chip = p.locator('.chip', { hasText: name }).first()
await chip.click()
await p.waitForTimeout(400)
const renamed = name + '改'
await p.locator('.editbox input').nth(0).fill(renamed)
await p.getByRole('button', { name: '保存', exact: true }).click()
await p.waitForTimeout(1400)
const texts2 = await p.evaluate(() => Array.from(document.querySelectorAll('.chip span')).map(x => x.textContent.trim()))
rec('标签改名生效', texts2.includes(renamed) && !texts2.includes(name), renamed)

// 删除（自动确认）
p.on('dialog', d => d.accept())
await p.locator('.chip', { hasText: renamed }).first().click()
await p.waitForTimeout(400)
await p.getByRole('button', { name: '删除', exact: true }).click()
await p.waitForTimeout(1500)
const finalCount = await p.locator('.chip').count()
rec('删除标签后列表恢复', finalCount === before, `${finalCount} vs ${before}`)

await p.screenshot({ path: SHOT + '/r18_tag_manage.png' })
rec('无 JS 错误 / 5xx', errs.length === 0, errs.slice(0, 3).join(' | '))
await b.close()
const bad = out.filter(x => !x.ok)
console.log(`\n${out.length - bad.length}/${out.length} passed`)
process.exit(bad.length ? 1 : 0)

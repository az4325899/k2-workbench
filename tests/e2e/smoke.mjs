// Playwright 端到端冒烟：需要先启动服务（python -m uvicorn app:app --port 8788）
// 运行：PLAYWRIGHT_BROWSERS_PATH=<pw-browsers> node tests/e2e/smoke.mjs
import { chromium } from 'playwright'

const BASE = process.env.BASE || 'http://127.0.0.1:8788'
const out = []
const log = (k, v) => { out.push(`${k}: ${JSON.stringify(v)}`); console.log(k, v) }

const b = await chromium.launch()
const page = await b.newPage({ viewport: { width: 1600, height: 1000 } })
const errs = []
page.on('pageerror', e => errs.push(e.message))
page.on('console', m => { if (m.type() === 'error') errs.push(m.text()) })

await page.goto(BASE + '/', { waitUntil: 'networkidle' })
await page.waitForTimeout(2500)
log('boot', await page.evaluate(() => ({
  title: document.title,
  zones: !!document.querySelector('header.top') && !!document.querySelector('main.wb')
    && !!document.querySelector('aside.insp') && !!document.querySelector('footer.foot'),
  batches: document.querySelectorAll('.proj .item').length,
})))

// 命令面板
await page.keyboard.press('Control+k')
await page.waitForTimeout(600)
log('palette', await page.evaluate(() => ({ open: !!document.querySelector('.pal'), n: document.querySelectorAll('.pal .item').length })))
await page.keyboard.press('Escape')

// 工作区切换（RC1.7：创作工作台与作品画廊彻底分开）
const ws = []
for (const title of ['作品画廊', '模型资源中心', '标签与提示词库', '风格实验室', '任务中心', '创作工作台']) {
  await page.evaluate(t => {
    const btn = Array.from(document.querySelectorAll('nav.rail button')).find(b => (b.title || '').includes(t))
    if (btn) btn.click()
  }, title)
  await page.waitForTimeout(900)
  ws.push(await page.evaluate(() => document.querySelector('main')?.className || ''))
}
log('workspaces', ws)
const want = ['gal', 'mc', 'lib', 'mx', 'queue', 'wb']
log('workspaces_ok', ws.every((c, i) => c.includes(want[i])))
log('errors', errs)
await b.close()
const failed = errs.length > 0 || !out.find(x => x.startsWith('boot: {"title'))
  || !out.find(x => x.startsWith('workspaces_ok: true'))
process.exit(failed ? 1 : 0)

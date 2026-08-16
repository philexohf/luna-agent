import { chromium } from '@playwright/test'

const browser = await chromium.launch()
const page = await browser.newPage()
page.on('console', (m) => {
  const t = m.text()
  if (t.includes('[debug]')) console.log(t)
})
await page.goto('http://127.0.0.1:5173/learn', { waitUntil: 'networkidle' })
await page.waitForTimeout(800)
await page.getByPlaceholder(/问我任何问题/).fill('你好，请只回复两个字：收到')
await page.getByRole('button', { name: '发送' }).click()
for (let i = 0; i < 20; i++) {
  await page.waitForTimeout(5000)
  const state = await page.evaluate(() => {
    const s = window.__stores.chat.getState()
    return JSON.stringify({
      busy: s.busy,
      n: s.messages.length,
      last: s.messages.length
        ? s.messages[s.messages.length - 1]
        : null,
      tools: s.tools.length,
    }).slice(0, 300)
  })
  console.log(`[debug] t+${(i + 1) * 5}s ${state}`)
  const done = await page.evaluate(() => !window.__stores.chat.getState().busy)
  if (done && i > 1) break
}
await browser.close()

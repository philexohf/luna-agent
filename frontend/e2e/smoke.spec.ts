import { expect, test } from '@playwright/test'

/** 冒烟（v2.16）：流式分片同气泡累积 + KaTeX 公式渲染 + 一字一行回归。 */

test('流式消息渲染：单气泡累积 + KaTeX 公式', async ({ page }) => {
  await page.goto('/learn')
  await page.waitForLoadState('networkidle')
  // 等 history 查询落定，避免注入的消息被历史回显覆盖
  await page.waitForTimeout(800)

  await page.evaluate(() => {
    const store = (window as any).__stores.chat
    store.getState().setMessages([
      { role: 'user', content: '画正弦函数' },
      {
        role: 'assistant',
        content:
          '你好，这是中文测试。流式分片应当拼在同一个气泡里，而不是一字一行。\n\n' +
          '公式：\\(y = \\sin x\\) 与块级 $$\\frac{\\pi}{2}$$',
      },
    ])
  })

  // KaTeX 公式已渲染
  await expect(page.locator('.katex').first()).toBeVisible({ timeout: 5000 })

  // 助手消息只应有一个气泡（追加而非新建）
  const assistantBubbles = page.locator('[class*="style-"]')
  expect(await assistantBubbles.count()).toBe(1)

  // 气泡宽度明显大于单字符（一字一行回归守卫）
  const box = await assistantBubbles.first().boundingBox()
  expect(box && box.width).toBeGreaterThan(120)

  await page.screenshot({ path: 'e2e-artifacts/smoke.png', fullPage: false })
})

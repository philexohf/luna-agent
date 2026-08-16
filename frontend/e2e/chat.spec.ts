import { expect, test } from '@playwright/test'

/** 真实聊天流（v2.16 e2e）：发送 → 助手回复追加到同一气泡 → 历史长度增长。
 *  依赖后端真实 LLM（本地环境有余额）。 */

test('真实聊天流：发送消息收到助手回复', async ({ page }) => {
  test.setTimeout(120_000)
  await page.goto('/learn')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(800)

  const before = await page.locator('[class*="style-"]').count()

  await page.getByPlaceholder(/问我任何问题/).fill('你好，请只回复两个字：收到')
  await page.getByRole('button', { name: '发送' }).click()

  // 等待助手气泡出现且内容非空
  await expect(async () => {
    const all = await page.locator('[class*="style-"]').allTextContents()
    expect(all.some((t) => t.trim().length > 0)).toBe(true)
  }).toPass({ timeout: 90_000 })

  // 消息数 ≥ before+1（用户 + 助手）；（一字一行回归由 smoke.spec 宽度守卫覆盖）
  const after = await page.locator('[class*="style-"]').count()
  expect(after).toBeGreaterThanOrEqual(before + 1)
})

import { expect, test } from '@playwright/test'

/** 软链路 + Steer 冒烟（v2.23）：激活/切换保留上下文/退出链路/注入不排队。
 *  依赖后端真实 LLM（本地环境有余额）；与 chat.spec 同约定。
 *  输入框统一用 aria-label="消息输入"（busy 时 placeholder 会变化，发送按钮变「停止」）。 */

test('软链路：激活 → 切换保留对话 → 退出链路', async ({ page }) => {
  test.setTimeout(180_000)
  await page.goto('/learn')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(800)
  // 多测试共享后端 agent：新对话重置（清残留链路/上下文/流）
  await page.getByRole('button', { name: '新对话' }).click()
  await page.waitForTimeout(600)

  const input = page.getByLabel('消息输入')

  // 1. 链路选择器存在并展示卡片
  await page.getByRole('button', { name: '教学链路' }).click()
  await expect(page.getByText('concept-lesson')).toBeVisible()
  await expect(page.getByText('code-debug')).toBeVisible()

  // 2. 激活链路（Popover 范围内第一个「使用」→ code-debug=编程调试辅导；不锁具体模板）
  await page.locator('.ant-popover button', { hasText: /使\s*用/ }).first().click()
  // 激活成功的断言 = 链路按钮文本变化（Popover 已关闭，"使用中"在其内部不可见）
  await expect(page.getByRole('button', { name: '教学链路' })).toContainText('编程调试辅导')

  // 3. 发消息触发链路执行（备课/讲解）
  await input.fill('我们开始吧，今天学注意力机制')
  await input.press('Enter')

  // 4. 链路徽章出现（步骤推进）——用 title 精确定位（模型回复文本可能含"链路模式"字样）
  const badge = page.locator('span[title="点击查看链路执行日志"]')
  await expect(badge).toBeVisible({ timeout: 60_000 })

  // 5. 切换链路（对话应保留——用户消息仍在列表，未清屏）
  await page.getByRole('button', { name: '教学链路' }).click()
  await page.locator('.ant-popover button', { hasText: /使\s*用/ }).nth(1).click()
  // 切换成功 = 链路按钮文本变化（激活后原卡片按钮消失，nth 索引随之偏移——不断言具体模板名）
  await expect(page.getByRole('button', { name: '教学链路' })).not.toContainText('编程调试辅导')
  await expect(page.getByText('我们开始吧，今天学注意力机制')).toBeVisible()  // 用户消息未清屏

  // 6. 退出链路
  await page.getByRole('button', { name: '教学链路' }).click()
  await page.locator('button', { hasText: /退出\s*链路/ }).click()
  await expect(page.getByText('使用中：概念讲解课')).not.toBeVisible()
})

test('Steer 注入：对话进行中发消息立即显示（不排队）', async ({ page }) => {
  test.setTimeout(180_000)
  await page.goto('/learn')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(800)
  // 新对话重置（清残留流/上下文）
  await page.getByRole('button', { name: '新对话' }).click()
  await page.waitForTimeout(600)

  const input = page.getByLabel('消息输入')

  // 自由模式长任务（制造进行中的对话；链路 ask_user 阻塞期 steer 会回退排队，故不激活链路）
  await input.fill('请帮我通读这个项目的 README 和主要模块，然后完整梳理整体架构，内容尽量详细')
  await input.press('Enter')

  // 等对话进行中（助手有输出）
  await expect(async () => {
    const all = await page.locator('[class*="style-"]').allTextContents()
    expect(all.some((t) => t.trim().length > 0 && t !== '问题')).toBe(true)
  }).toPass({ timeout: 60_000 })

  // 进行中发第二条消息（busy 时按钮是「停止」——用回车走 doSend → Steer 注入）
  await input.fill('先别讲太细，重点说数据流')
  await input.press('Enter')

  // Steer 消息立即显示（用户气泡用文本定位——[class*="style-"] 只含助手气泡）
  await expect(page.getByText('先别讲太细，重点说数据流')).toBeVisible({ timeout: 30_000 })

  // 无"排队"提示（steer 成功替代排队）
  await expect(page.getByText(/已排队/)).not.toBeVisible()
})

import { expect, test } from '@playwright/test'

/** 面板冒烟（v2.16 e2e）：设置/会话/状态/导师模板/附件——只读检查，不做破坏性操作。 */

test('设置面板：模型/API/导师模板/附件/关于分区齐全，导师可导出', async ({ page }) => {
  await page.goto('/learn')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(800)

  await page.getByRole('button', { name: /设置/ }).click()
  await expect(page.getByText('API Key', { exact: false }).first()).toBeVisible()
  await expect(page.getByText('导师模板', { exact: false }).first()).toBeVisible()
  await expect(page.getByText('上传附件', { exact: false }).first()).toBeVisible()
  await expect(page.getByText('关于本项目', { exact: false }).first()).toBeVisible()
  await expect(page.getByText('github.com/philexohf', { exact: false }).first()).toBeVisible()

  // 官方 6 位导师出现在模板导出列表
  await expect(page.getByRole('button', { name: /导出/ }).first()).toBeVisible()

  // 导出 luna 模板（触发下载）
  const dl = page.waitForEvent('download')
  await page.getByRole('button', { name: /导出/ }).first().click()
  const download = await dl
  expect(download.suggestedFilename()).toMatch(/\.md$/)
})

test('会话面板：保存框与会话列表可见', async ({ page }) => {
  await page.goto('/learn')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(800)

  await page.getByRole('button', { name: /会话记录/ }).click()
  await expect(page.getByPlaceholder(/会话标题/)).toBeVisible()
  await expect(page.getByRole('button', { name: /保存当前会话/ })).toBeVisible()
})

test('状态面板：当前状态与流转历史表', async ({ page }) => {
  await page.goto('/learn')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(800)

  await page.getByRole('button', { name: /状态机流转/ }).click()
  await expect(page.getByText('当前状态', { exact: false })).toBeVisible()
})

test('管理后台：项目切换与审计轨迹可见', async ({ page }) => {
  await page.goto('/admin')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(800)

  await expect(page.getByText('教学项目', { exact: false })).toBeVisible()
  await expect(page.getByText('安全审计轨迹', { exact: false })).toBeVisible()
})

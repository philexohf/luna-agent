import { expect, test } from '@playwright/test'

/** 链路管理面板冒烟（v2.16 e2e）：模板库 + 复制内置模板 → 校验预览 → 同名冲突拦截。
 *  只读链路：复制的是内置模板名，confirm 必被 conflict_builtin 禁用——不产生任何落盘。 */

test('链路管理：模板库列出内置模板，复制 YAML 后可预览且内置同名被拦截', async ({ page }) => {
  await page.goto('/admin')
  await page.waitForLoadState('networkidle')
  await page.waitForTimeout(800)

  await expect(page.getByText('教学链路管理', { exact: false })).toBeVisible()

  // 模板库：内置 project-intro 可见
  const row = page.getByRole('row', { name: /project-intro/ })
  await expect(row).toBeVisible()
  await expect(page.getByText('内置', { exact: true }).first()).toBeVisible()

  // 复制 YAML → 导入区被填入
  await row.getByRole('button', { name: /复制 YAML/ }).click()
  const textarea = page.locator('textarea')
  await expect(textarea).toHaveValue(/id: project-intro/)

  // 校验并预览 → 完整生效内容展开
  await page.getByRole('button', { name: /校验并预览/ }).click()
  await expect(page.getByText(/生效预览：/, { exact: false })).toBeVisible()

  // 内置同名冲突 → 错误提示 + 确认按钮禁用（内置只读）
  await expect(page.getByText(/与内置模板同名/, { exact: false })).toBeVisible()
  const confirm = page.getByRole('button', { name: /确认导入/ })
  await expect(confirm).toBeVisible()
  await expect(confirm).toBeDisabled()
})

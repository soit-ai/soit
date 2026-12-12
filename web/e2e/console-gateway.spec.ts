import { expect, test } from '@playwright/test'

import { mockGateway } from './gateway-fixtures'
import { mockShellApi } from './helpers'

const ok = (data: unknown) => JSON.stringify({ success: true, code: 'OK', message: 'OK', data })

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'e2e-token')
    localStorage.setItem('soit-console-theme', 'dark')
  })
  await mockShellApi(page)
})

test('the gateway lists each outside caller with its entry, outcomes and spend', async ({ page }) => {
  let asked: URL | null = null
  await mockGateway(page, (url) => {
    asked = url
  })

  await page.goto('/govern/gateway', { waitUntil: 'domcontentloaded' })

  const rows = page.getByTestId('gateway-caller-row')
  await expect(rows).toHaveCount(3)
  const ci = rows.filter({ hasText: 'CI pipeline' })
  await expect(ci).toContainText('sk-soit-ci')
  await expect(ci).toContainText('OpenAI')
  await expect(ci).toContainText('1,200')
  await expect(ci).toContainText('$12.50')
  await expect(rows.filter({ hasText: 'Claude Code' })).toContainText('revoked')
  await expect(rows.filter({ hasText: 'Claude Code' })).toContainText('MCP')
  await expect(rows.filter({ hasText: 'Test User' })).toContainText('signed in, no key')

  // The window asked for is the one picked: seven days by default.
  await expect.poll(() => asked?.searchParams.get('since')).toBeTruthy()
  const since = new Date(asked!.searchParams.get('since') as string).getTime()
  expect(Date.now() - since).toBeGreaterThan(6.9 * 24 * 3_600_000)

  await expect(page.getByText('1,232')).toBeVisible()
  await page.getByRole('button', { name: /MCP clients/ }).click()
  await expect(rows).toHaveCount(1)
  await expect(rows).toContainText('Claude Code')
})

test('a caller opens its own runs through its entry', async ({ page }) => {
  await mockGateway(page)
  let listed: URL | null = null
  await page.route('**/api/v1/runs?**', (route) => {
    listed = new URL(route.request().url())
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: ok({ items: [], next_page_token: null, page_size: 50 }),
    })
  })

  await page.goto('/govern/gateway', { waitUntil: 'domcontentloaded' })
  await page.getByTestId('gateway-caller-row').filter({ hasText: 'Claude Code' }).getByRole('button', { name: 'Runs' }).click()

  await expect(page).toHaveURL(/\/observe\/runs\?/)
  await expect(page.getByRole('button', { name: 'via MCP ×' })).toBeVisible()
  await expect.poll(() => listed?.searchParams.get('entry')).toBe('mcp')
  expect(listed!.searchParams.get('api_key_id')).toBe('key_claude')
  expect(listed!.searchParams.get('source')).toBe('gateway')
})

test('what governs the gateway opens where each is managed', async ({ page }) => {
  await mockGateway(page)

  await page.goto('/govern/gateway', { waitUntil: 'domcontentloaded' })
  const panel = page.locator('.panel', { hasText: 'What governs these calls' })
  await expect(panel).toContainText('1 active')
  await expect(panel).toContainText('1 active · names callers use')
  await expect(panel).toContainText('1 active · 1 at risk or spent')

  await panel.getByRole('link', { name: /Virtual models/ }).click()
  await expect(page).toHaveURL(/\/build\/models\?tab=virtual$/)
  await expect(page.getByRole('tab', { name: /Virtual/ })).toHaveAttribute('aria-selected', 'true')
})

test('the gateway shows where each client connects', async ({ page }) => {
  await mockGateway(page)

  await page.goto('/govern/gateway', { waitUntil: 'domcontentloaded' })
  const panel = page.locator('.panel', { hasText: 'Connect a client' })

  await expect(panel.getByText(/^https?:\/\/[^ ]+\/v1$/)).toBeVisible()
  await expect(panel.getByText(/^https?:\/\/[^ ]+\/mcp$/)).toBeVisible()
  await expect(panel).toContainText('Anthropic Messages')
})

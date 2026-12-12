/** Mocks for Govern › Gateway, shared by its specs. */
import type { Page } from '@playwright/test'

const ok = (data: unknown) => JSON.stringify({ success: true, code: 'OK', message: 'OK', data })

const json = (page: Page, pattern: string, data: unknown) =>
  page.route(pattern, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: ok(data) }),
  )

const SEEN = new Date(Date.now() - 5 * 60_000).toISOString()

export const CALLERS = [
  {
    entry: 'openai',
    api_key_id: 'key_ci',
    user_id: null,
    runs: 1200,
    failed: 3,
    refused: 2,
    waiting_approval: 0,
    sessions: 40,
    end_users: 5,
    first_seen_at: SEEN,
    last_seen_at: SEEN,
    charges: { entry_count: 1200, amounts: { USD: '12.5' } },
  },
  {
    entry: 'mcp',
    api_key_id: 'key_claude',
    user_id: null,
    runs: 30,
    failed: 1,
    refused: 4,
    waiting_approval: 2,
    sessions: 6,
    end_users: 1,
    first_seen_at: SEEN,
    last_seen_at: SEEN,
    charges: { entry_count: 0, amounts: {} },
  },
  {
    entry: 'tools_api',
    api_key_id: null,
    user_id: 'user-1',
    runs: 2,
    failed: 0,
    refused: 0,
    waiting_approval: 0,
    sessions: 0,
    end_users: 0,
    first_seen_at: SEEN,
    last_seen_at: SEEN,
    charges: { entry_count: 0, amounts: {} },
  },
]

const key = (id: string, name: string, prefix: string, status = 'active') => ({
  id,
  tenant_id: 'tenant-1',
  workspace_id: 'workspace-1',
  user_id: 'user-1',
  name,
  key_prefix: prefix,
  status,
  scopes: ['read', 'write'],
  created_at: SEEN,
  updated_at: SEEN,
})

export async function mockGateway(page: Page, onCallers?: (url: URL) => void) {
  await page.route('**/api/v1/runs/gateway/callers**', (route) => {
    onCallers?.(new URL(route.request().url()))
    return route.fulfill({ status: 200, contentType: 'application/json', body: ok(CALLERS) })
  })
  await json(page, '**/api/v1/api-keys?**', {
    items: [key('key_ci', 'CI pipeline', 'sk-soit-ci'), key('key_claude', 'Claude Code', 'sk-soit-cc', 'revoked')],
    next_page_token: null,
    page_size: 100,
  })
  await json(page, '**/api/v1/workspaces/workspace-1/members', [
    { user_id: 'user-1', email: 'me@x.io', name: 'Test User', role: 'Owner', status: 'active', created_at: SEEN },
  ])
  await json(page, '**/api/v1/modelhub/virtual-models', [
    { id: 'vm_1', slug: 'fast', name: 'Fast', targets: ['model:a'], status: 'active', ref: 'vmodel:fast' },
  ])
  await json(page, '**/api/v1/billing/budgets/statuses', [
    {
      budget: { id: 'bud_1', name: 'Team', status: 'active', amount: '100', currency: 'USD' },
      period_start: SEEN,
      resets_at: SEEN,
      spent: '90',
      remaining: '10',
      percent: '90',
      forecast: '120',
    },
  ])
}

import { expect, test, type Page } from '@playwright/test'

import { mockShellApi } from './helpers'

const ok = (data: unknown) =>
  JSON.stringify({ success: true, code: 'OK', message: 'OK', data })

const json = (page: Page, pattern: string, data: unknown) =>
  page.route(pattern, (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: ok(data) }),
  )

const NOW = '2026-08-29T13:00:00Z'

const workflowWorkbench = {
  summary: {
    total_workflows: 3,
    published_workflows: 2,
    running_workflows: 1,
    today_runs: 2148,
    avg_latency_ms: 1800,
    success_rate: 0.984,
    recent_exceptions: 1,
    updated_at: NOW,
  },
  tabs: { all: 3, high_volume: 1, publishing: 1, abnormal: 0, draft: 1 },
  items: [
    { id: 'ticket-escalation', name: 'ticket-escalation', summary: 'triage → enrich → route', status: 'running', linked_agents: [], linked_agent_count: 0, today_runs: 412, avg_latency_ms: 1800, success_rate: 0.992, recent_exception_count: 0, owner: 'Jude', last_run_at: NOW, action_enabled: true, updated_at: NOW, node_count: 7, recent_outcomes: ['succeeded', 'succeeded', 'failed', 'succeeded', 'running'] },
    { id: 'docs-nightly-sync', name: 'docs-nightly-sync', summary: 'crawl → chunk → embed', status: 'publishing', linked_agents: [], linked_agent_count: 0, today_runs: 96, avg_latency_ms: 4200, success_rate: 0.974, recent_exception_count: 1, owner: 'Wei', last_run_at: NOW, action_enabled: true, updated_at: NOW, node_count: 5, recent_outcomes: ['succeeded', 'failed'] },
    { id: 'churn-signal-scan', name: 'churn-signal-scan', summary: 'query → score → draft', status: 'draft', linked_agents: [], linked_agent_count: 0, today_runs: 0, avg_latency_ms: null, success_rate: null, recent_exception_count: 0, owner: 'Jude', last_run_at: null, action_enabled: false, updated_at: NOW, node_count: null, recent_outcomes: [] },
  ],
  next_page_token: null,
  page_size: 50,
}

const knowledgeWorkbench = {
  summary: {
    total_knowledge_bases: 3,
    ready_knowledge_bases: 2,
    total_documents: 1626,
    total_chunks: 24212,
    today_calls: 4044,
    avg_latency_ms: 240,
    hit_rate: 0.87,
    recent_exceptions: 1,
    updated_at: NOW,
  },
  tabs: { all: 3, high_volume: 1, low_hit: 1, slow: 0, unconfigured: 0 },
  items: [
    { id: 'product-docs', name: 'product-docs', description: 'public docs site', status: 'ready', knowledge_type: 'vector', content_source: 'Crawler', document_count: 1204, chunk_count: 18392, today_calls: 2381, avg_latency_ms: 212, hit_rate: 0.91, recent_exception_count: 0, owner: 'Jude', last_sync_at: NOW, action_enabled: true, updated_at: NOW },
    { id: 'support-macros', name: 'support-macros', description: 'canned replies', status: 'ready', knowledge_type: 'vector', content_source: 'Upload', document_count: 86, chunk_count: 1022, today_calls: 944, avg_latency_ms: 180, hit_rate: 0.88, recent_exception_count: 0, owner: 'Wei', last_sync_at: NOW, action_enabled: true, updated_at: NOW },
    { id: 'billing-policies', name: 'billing-policies', description: 'scanned PDFs', status: 'error', knowledge_type: 'vector', content_source: 'Upload', document_count: 24, chunk_count: 388, today_calls: 207, avg_latency_ms: 610, hit_rate: 0.61, recent_exception_count: 3, owner: 'Ming', last_sync_at: NOW, action_enabled: true, updated_at: NOW },
  ],
  next_page_token: null,
  page_size: 50,
}

const plugins = {
  items: [
    { id: 'k8s-toolkit', name: 'k8s-toolkit', version: '1.4.2', publisher: 'soit-labs', plugin_type: 'mcp', status: 'active', description: 'Kubernetes operations', spec_json: {}, manifest_json: {}, publish_status: 'published', installed_count: 1, installed: true, enabled: true },
    { id: 'helpdesk-api', name: 'helpdesk-api', version: '2.0.1', publisher: 'builtin', plugin_type: 'tool', status: 'active', description: 'Ticket read/write', spec_json: {}, manifest_json: {}, publish_status: 'published', installed_count: 1, installed: true, enabled: true },
    { id: 'incident-writeup', name: 'incident-writeup', version: '1.2.0', publisher: 'soit-labs', plugin_type: 'skill', status: 'active', description: 'Postmortem structure', spec_json: {}, manifest_json: {}, publish_status: 'published', installed_count: 1, installed: true, enabled: true },
    { id: 'cdn-tools', name: 'cdn-tools', version: '0.3.1', publisher: 'community', plugin_type: 'tool', status: 'active', description: 'CDN purge', spec_json: {}, manifest_json: {}, publish_status: 'published', installed_count: 1, installed: true, enabled: false },
  ],
  next_page_token: null,
  page_size: 100,
}

const modelOverview = {
  summary: {
    total_providers: 3,
    online_providers: 3,
    total_models: 6,
    month_tokens: 5_100_000,
    month_cost_amount: 35.51,
    currency: 'USD',
    avg_latency_ms: 1800,
  },
  model_tabs: { all: 6, text: 4, embedding: 1, rerank: 1 },
  provider_tabs: { all: 3, online: 3, offline: 0 },
  top_models: [
    { model_id: 'claude-sonnet-5', display_name: 'claude-sonnet-5', provider_name: 'Anthropic', request_count: 1942, month_tokens: 1_730_000, avg_latency_ms: 1800, month_cost_amount: 24.63, currency: 'USD' },
  ],
}

const modelLibrary = {
  tabs: { all: 6, text: 4, embedding: 1, rerank: 1 },
  items: [
    { id: 'pm_1', model_id: 'claude-sonnet-5', display_name: 'claude-sonnet-5', provider_id: 'p1', provider_name: 'Anthropic', provider_slug: 'anthropic', model_type: 'llm', status: 'available', context_window: 200000, unit_price: 3, currency: 'USD' },
    { id: 'pm_2', model_id: 'bge-m3', display_name: 'bge-m3', provider_id: 'p3', provider_name: 'vLLM', provider_slug: 'vllm', model_type: 'embedding', status: 'available', context_window: 8000, unit_price: 0, currency: 'USD' },
  ],
  next_page_token: null,
  page_size: 200,
}

const modelProviders = {
  tabs: { all: 3, online: 3, offline: 0 },
  items: [
    { id: 'p1', name: 'Anthropic', slug: 'anthropic', kind: 'anthropic', status: 'online', model_count: 4, available_model_count: 4, month_tokens: 1_900_000, month_cost_amount: 29.11, currency: 'USD' },
  ],
  next_page_token: null,
  page_size: 200,
}

const runsPage = {
  items: [
    { id: 'run_01J9KD84QF', trace_id: 'trace_4d19a2', attempt_no: 1, mode: 'chat', subject_kind: 'agent', subject_id: 'support-triage', status: 'succeeded', started_at: NOW, ended_at: NOW, duration_ms: 3100, created_at: NOW, updated_at: NOW, cost_amount: '0.750000', cost_currency: 'USD', observe_summary: { step_count: 6, tool_call_count: 2, child_run_count: 0, response_event_count: 14, citation_count: 1, audit_count: 2, cost_entry_count: 3 } },
    { id: 'run_01J9KD7Z2M', trace_id: 'trace_4d19a3', attempt_no: 1, mode: 'workflow', subject_kind: 'workflow', subject_id: 'ticket-escalation', status: 'succeeded', started_at: NOW, ended_at: NOW, duration_ms: 8900, created_at: NOW, updated_at: NOW, cost_amount: '1.200000', cost_currency: 'USD', observe_summary: { step_count: 7, tool_call_count: 1, child_run_count: 0, response_event_count: 9, citation_count: 0, audit_count: 2, cost_entry_count: 2 } },
    { id: 'run_01J9KD6H0T', trace_id: 'trace_4d19a4', attempt_no: 1, mode: 'task', subject_kind: 'agent', subject_id: 'billing-audit', status: 'failed', started_at: NOW, ended_at: NOW, duration_ms: 1200, created_at: NOW, updated_at: NOW, cost_amount: null, cost_currency: null, observe_summary: { step_count: 3, tool_call_count: 0, child_run_count: 0, response_event_count: 4, citation_count: 0, audit_count: 1, cost_entry_count: 1 } },
  ],
  next_page_token: null,
  page_size: 200,
}

const runAudits = {
  items: [
    { audit_id: 'aud_77b2', run_id: 'run_01J9KD84QF', step_id: 'st_1', step_type: 'policy_gate', outcome: 'succeeded', gateway_type: 'intent-screen', preview: 'matched "infra.restart.staging"', truncated: false, timestamp: NOW },
    { audit_id: 'aud_77b9', run_id: 'run_01J9KD6H0T', step_id: 'st_3', step_type: 'tool_call', outcome: 'blocked', gateway_type: 'egress-allowlist', preview: 'destination not in allowlist', truncated: false, timestamp: NOW },
  ],
  next_page_token: null,
  page_size: 5,
}

const agentWorkbench = {
  summary: { total_agents: 2, configured_agents: 2, running_agents: 1, today_calls: 699, avg_latency_ms: 1800, success_rate: 0.983, pending_exceptions: 1, updated_at: NOW },
  tabs: { all: 2, high_calls: 1, low_success: 0, long_latency: 0, unconfigured: 0 },
  items: [
    { id: 'support-triage', name: 'support-triage', description: 'Ticket triage', status: 'running', capabilities: [{ type: 'tool', label: 'helpdesk-api' }], today_calls: 412, avg_latency_ms: 1800, success_rate: 0.983, recent_exception_count: 0, owner: 'Jude', last_run_at: NOW, action_enabled: true, updated_at: NOW },
    { id: 'billing-audit', name: 'billing-audit', description: 'Invoice checks', status: 'abnormal', capabilities: [], today_calls: 64, avg_latency_ms: 2400, success_rate: 0.81, recent_exception_count: 3, owner: 'Ming', last_run_at: NOW, action_enabled: true, updated_at: NOW },
  ],
  next_page_token: null,
  page_size: 4,
}

const observeDashboard = {
  overview: { workspace_health_score: 92, workspace_health_status: 'healthy', active_alert_count: 1, sampling_rate: 1, sampling_status: 'full', refreshed_at: NOW },
  metric_cards: [
    { id: 'cost_today', label: 'Spend', value: '$41.32', delta: '−8.1%', trend: [], tone: 'green' },
  ],
  priority_alert: null,
  tabs: [],
  section: { id: 'agent_health', empty_state: null },
  recent_runs: [],
}

const threads = {
  items: [
    { id: 'thread_8f2c', tenant_id: 't1', workspace_id: 'w1', agent_id: 'ops-copilot', title: 'checkout-api 502s', status: 'active', thread_type: 'chat', message_count: 4, last_message_at: NOW, knowledge_config_json: {}, tool_config_json: {}, metadata_json: {}, default_model_ref: 'claude-sonnet-5', created_at: NOW, updated_at: NOW },
    { id: 'thread_8e01', tenant_id: 't1', workspace_id: 'w1', agent_id: 'ops-copilot', title: 'staging deploy window', status: 'active', thread_type: 'chat', message_count: 2, last_message_at: NOW, knowledge_config_json: {}, tool_config_json: {}, metadata_json: {}, default_model_ref: 'claude-sonnet-5', created_at: NOW, updated_at: NOW },
  ],
  next_page_token: null,
  page_size: 50,
}

const threadDetail = {
  thread: threads.items[0],
  messages: [
    { id: 'm1', tenant_id: 't1', workspace_id: 'w1', thread_id: 'thread_8f2c', sequence_no: 1, role: 'user', content: 'restart the checkout-api deployment in staging', message_type: 'text', status: 'completed', content_json: {}, citations_json: [], attachments_json: [], tool_calls_json: [], metadata_json: {}, created_by: 'Jude', created_at: NOW },
    { id: 'm2', tenant_id: 't1', workspace_id: 'w1', thread_id: 'thread_8f2c', run_id: 'run_01J9KD7Z2M', sequence_no: 2, role: 'assistant', content: 'Restarted deployment/checkout-api in ns/staging.', message_type: 'text', status: 'completed', content_json: {}, citations_json: [], attachments_json: [], tool_calls_json: [], metadata_json: {}, created_at: NOW },
  ],
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('token', 'e2e-token')
    localStorage.setItem('soit-console-theme', 'dark')
  })
  await mockShellApi(page)
  await json(page, '**/api/v1/runs?**', runsPage)
  await json(page, '**/api/v1/runs/audits**', runAudits)
  await json(page, '**/api/v1/agents/workbench**', agentWorkbench)
  await json(page, '**/api/v1/observe/dashboard**', observeDashboard)
  await json(page, '**/api/v1/threads?**', threads)
  await json(page, '**/api/v1/threads/thread_8f2c', threadDetail)
  await json(page, '**/api/v1/threads/thread_8e01', { thread: { id: 'thread_8e01', agent_id: 'ops-copilot', title: 'staging deploy window', status: 'active', thread_type: 'chat', message_count: 2, created_at: NOW, updated_at: NOW }, messages: [] })
  await json(page, '**/api/v1/workflows/workbench**', workflowWorkbench)
  await json(page, '**/api/v1/knowledge/workbench**', knowledgeWorkbench)
  await json(page, '**/api/v1/plugins?**', plugins)
  await json(page, '**/api/v1/modelhub/workbench/overview**', modelOverview)
  await json(page, '**/api/v1/modelhub/workbench/models**', modelLibrary)
  await json(page, '**/api/v1/modelhub/workbench/providers**', modelProviders)
})

test('overview aggregates runs into the outcome chart and recent list', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' })

  await expect(page.getByRole('heading', { name: 'Overview' })).toBeVisible()
  // Three runs sampled: two settled succeeded, one failed → 66.7% pass.
  await expect(page.getByText('66.7%')).toBeVisible()
  await expect(page.locator('.bars .col')).toHaveCount(24)
  await expect(page.locator('.runid', { hasText: 'run_01J9KD84QF' })).toBeVisible()

  // The governance feed reads gateway audits, not a fixture list.
  await expect(page.locator('.feed').getByText('intent-screen')).toBeVisible()
})

test('overview recent-run row opens the run detail route', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await page.locator('.runid', { hasText: 'run_01J9KD6H0T' }).click()
  await expect(page).toHaveURL(/\/observe\/runs\/run_01J9KD6H0T/)
})

test('overview surfaces an empty governance feed rather than fixtures', async ({ page }) => {
  await json(page, '**/api/v1/runs/audits**', { items: [], next_page_token: null, page_size: 5 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(page.getByText('Quiet so far.', { exact: false })).toBeVisible()
})

test('overview counts the whole window from the run summary, not the sample', async ({ page }) => {
  // The run list caps a page at 100 rows; the tiles must not report that cap
  // as the window's volume.
  await json(page, '**/api/v1/runs/summary/window**', {
    since: NOW,
    until: null,
    total: 1284,
    succeeded: 1268,
    failed: 15,
    running: 1,
    pass_rate: 0.9883,
    charges: { entry_count: 0, amounts: {} },
  })
  await page.goto('/', { waitUntil: 'domcontentloaded' })

  await expect(page.locator('.tile', { hasText: 'in the last 24h' })).toContainText('1,284')
  await expect(page.getByText('1268 pass · 1 in flight · 15 failed')).toBeVisible()
  await expect(page.getByRole('main').getByText('98.8%')).toBeVisible()
})

test('overview labels governance audits by operation and time of record', async ({ page }) => {
  // Governance audits carry no gateway timestamp and record `allow` rather
  // than `succeeded`; they must read as the decision, not as a failure.
  await json(page, '**/api/v1/runs/audits**', {
    items: [
      { audit_id: 'aud_rot', run_id: 'run_01J9KD84QF', step_id: '', step_type: 'security', outcome: 'allow', gateway_type: 'security', operation: 'secrets.rotate', timestamp: null, created_at: '2026-08-29T12:58:07', truncated: false },
    ],
    next_page_token: null,
    page_size: 5,
  })
  await page.goto('/', { waitUntil: 'domcontentloaded' })

  const entry = page.locator('.feed li', { hasText: 'secrets.rotate' })
  await expect(entry).toContainText('12:58:07Z')
  await expect(entry.locator('.fico')).not.toHaveClass(/t-bad/)
})

test('knowledge list filters by source kind and opens the library detail', async ({ page }) => {
  await page.goto('/build/knowledge', { waitUntil: 'domcontentloaded' })

  await expect(page.getByText('product-docs')).toBeVisible()
  // The server title-cases the documents' source_kind: a crawler library
  // arrives as "Crawler", which the Web crawl chip must still claim.
  await page.locator('.fchip', { hasText: 'Web crawl' }).click()
  await expect(page.getByText('product-docs')).toBeVisible()
  await expect(page.getByText('support-macros')).toHaveCount(0)
  await page.locator('.fchip', { hasText: 'Upload' }).click()
  await expect(page.getByText('support-macros')).toBeVisible()
  await expect(page.getByText('product-docs')).toHaveCount(0)

  await page.locator('.fchip', { hasText: 'All' }).click()
  await page.getByText('product-docs').click()
  await expect(page).toHaveURL(/\/build\/knowledge\/product-docs/)
})

test('knowledge retrieval testing calls the query endpoint', async ({ page }) => {
  await json(page, '**/api/v1/knowledge/product-docs', {
    id: 'product-docs',
    name: 'product-docs',
    status: 'active',
    visibility: 'workspace',
    knowledge_type: 'vector',
    settings_json: { source_uri: 'https://docs.acme.io' },
    chunking_json: { chunk_size: 512, chunk_overlap: 64 },
    retrieval_json: { top_k: 5, use_rerank: true },
    doc_count: 1204,
    chunk_count: 18392,
    tags: [],
    created_at: NOW,
    updated_at: NOW,
  })
  await json(page, '**/api/v1/knowledge/product-docs/documents**', [])
  await json(page, '**/api/v1/knowledge/product-docs/indexes**', [])
  await json(page, '**/api/v1/knowledge/product-docs/usages**', [])

  let queryBody: Record<string, unknown> | null = null
  await page.route('**/api/v1/knowledge/product-docs/query', (route) => {
    queryBody = route.request().postDataJSON()
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: ok({
        total: 1,
        citations: [],
        results: [
          {
            chunk_id: 'ck_4a91#13',
            document_id: '/guides/getting-started.md',
            score: 0.92,
            text: 'Secrets are referenced as vault:name and resolved at call time.',
            snippets: [],
            metadata: {},
          },
        ],
      }),
    })
  })

  await page.goto('/build/knowledge/product-docs', { waitUntil: 'domcontentloaded' })
  await page.getByRole('button', { name: /Retrieval testing/ }).click()

  await page.locator('.fsearch input').fill('how do I rotate a secret?')
  await page.getByText('Run query').click()

  await expect(page.getByText('Secrets are referenced as vault:name', { exact: false })).toBeVisible()
  // The base's configured retrieval settings drive the request, not UI defaults.
  expect(queryBody).toMatchObject({ query: 'how do I rotate a secret?', top_k: 5, use_rerank: true })
})

test('plugins installed table filters and persists the enable toggle', async ({ page }) => {
  let enabledCall: { url: string; body: unknown } | null = null
  await page.route('**/api/v1/plugins/*/enabled', (route) => {
    enabledCall = { url: route.request().url(), body: route.request().postDataJSON() }
    return route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: ok({ id: 'inst_1', plugin_version_id: 'v1', enabled: true, state: 'active', config_json: {} }),
    })
  })

  await page.goto('/build/plugins', { waitUntil: 'domcontentloaded' })

  await expect(page.getByText('k8s-toolkit', { exact: true })).toBeVisible()
  await page.locator('.fchip', { hasText: 'Skills' }).click()
  await expect(page.getByText('incident-writeup', { exact: true })).toBeVisible()
  await expect(page.getByText('k8s-toolkit', { exact: true })).toHaveCount(0)

  await page.locator('.fchip', { hasText: 'Disabled' }).click()
  const toggle = page.getByRole('switch', { name: 'cdn-tools' })
  await expect(toggle).toHaveAttribute('aria-checked', 'false')
  await toggle.click()

  // The toggle writes through to the registry, not just local state.
  await expect.poll(() => enabledCall).not.toBeNull()
  expect(enabledCall!.url).toContain('/plugins/cdn-tools/enabled')
  expect(enabledCall!.body).toMatchObject({ enabled: true })
})

test('models library filters by capability', async ({ page }) => {
  await page.goto('/build/models', { waitUntil: 'domcontentloaded' })

  await expect(page.getByText('Anthropic', { exact: true }).first()).toBeVisible()
  await page.getByRole('tab', { name: /Library/ }).click()
  await expect(page.getByText('claude-sonnet-5').first()).toBeVisible()

  await page.locator('.fchip', { hasText: 'Embedding' }).click()
  await expect(page.getByText('bge-m3').first()).toBeVisible()
  await expect(page.getByText('claude-sonnet-5')).toHaveCount(0)
})

test('chat wraps the assistant-ui thread in the console shell', async ({ page }) => {
  await page.goto('/chat', { waitUntil: 'domcontentloaded' })

  // The rail and header are the console's own.
  await expect(page.getByRole('heading', { name: 'Chat' })).toBeVisible()
  await expect(page.locator('.thread.on')).toContainText('checkout-api 502s')
  await expect(page.locator('.chat-head')).toContainText('ops-copilot')

  // The conversation is the shared assistant-ui thread, mounted rather than
  // reimplemented: the console must not ship its own message list or composer.
  await expect(page.locator('.chatpane-thread')).toBeVisible()
  await expect(page.locator('.msgs')).toHaveCount(0)
  await expect(page.locator('.composer-box')).toHaveCount(0)
  // The governance note under the thread stays.
  await expect(page.locator('.composer-note')).toContainText('governed runs')
})

test('chat selects a thread from the rail', async ({ page }) => {
  await page.goto('/chat', { waitUntil: 'domcontentloaded' })

  await expect(page.locator('.thread.on')).toContainText('checkout-api 502s')
  await page.locator('.thread', { hasText: 'staging deploy window' }).click()
  await expect(page.locator('.thread.on')).toContainText('staging deploy window')
})

test('settings redirects to account and navigates sections via the subnav', async ({ page }) => {
  await json(page, '**/api/v1/workspaces/*/members', [
    { user_id: 'u_1', email: 'zzpd106@gmail.com', name: 'Jude', role: 'owner', status: 'active' },
    { user_id: 'u_2', email: 'wei@acme.io', name: 'Wei', role: 'admin', status: 'active' },
  ])
  await json(page, '**/api/v1/billing/budgets/statuses', [
    {
      budget: {
        id: 'bud_001',
        name: 'Workspace monthly',
        scope_kind: 'workspace',
        scope_id: null,
        period: 'month',
        amount: '1000.000000',
        currency: 'USD',
        thresholds: [80, 100],
        hard_stop: true,
        status: 'active',
        created_by: 'u_1',
        created_at: NOW,
        updated_at: NOW,
      },
      period_start: NOW,
      resets_at: NOW,
      spent: '612.400000',
      remaining: '387.600000',
      percent: '61.24',
      forecast: '900.000000',
    },
  ])

  await page.goto('/settings', { waitUntil: 'domcontentloaded' })
  await expect(page).toHaveURL(/\/settings\/account/)
  await expect(page.getByText('Display name')).toBeVisible()

  await page.locator('.subnav .sl', { hasText: 'Team' }).click()
  await expect(page).toHaveURL(/\/settings\/team/)
  await expect(page.getByText('wei@acme.io')).toBeVisible()

  // Billing reads the workspace's budgets; Community keeps no credit ledger.
  await page.locator('.subnav .sl', { hasText: 'Billing' }).click()
  await expect(page.getByRole('cell', { name: 'Workspace monthly' })).toBeVisible()
  await expect(page.locator('.tile', { hasText: 'Workspace spend' })).toContainText('612.4 USD')
  await expect(page.locator('.tile', { hasText: 'Workspace spend' })).toContainText(
    'of 1,000 USD this month',
  )
  await expect(page.getByRole('cell', { name: '61%' })).toBeVisible()

  await page.locator('.subnav .sl', { hasText: 'About' }).click()
  await expect(page.getByText('github.com/soit-ai/soit')).toBeVisible()
})

const diagnosticsWith = (edition: Record<string, unknown>) => ({
  generated_at: NOW,
  version: '1.3.0',
  environment: 'production',
  overall_status: 'healthy',
  dependencies: [],
  process: { uptime_seconds: 900, rss_bytes: 1, thread_count: 8 },
  workspace: {},
  edition: { enabled_features: [], ignored_entitlements: [], extensions: [], ...edition },
})

test('about names the edition the license gives, and why a license gives none', async ({ page }) => {
  await json(
    page,
    '**/api/v1/diagnostics',
    diagnosticsWith({
      edition: 'enterprise',
      license_status: 'active',
      license_id: 'lic_acme',
      customer_id: 'acme',
      days_left: 300,
    }),
  )
  await page.goto('/settings/about', { waitUntil: 'domcontentloaded' })
  await expect(page.getByText('Enterprise · license lic_acme for acme · 300 days left')).toBeVisible()

  await json(
    page,
    '**/api/v1/diagnostics',
    diagnosticsWith({ edition: 'community', license_status: 'expired', reason: 'the license has expired' }),
  )
  await page.reload({ waitUntil: 'domcontentloaded' })
  await expect(page.getByText('Community · license not applied: the license has expired')).toBeVisible()
})

test('side panel shows live counts for the pillar on screen', async ({ page }) => {
  await page.goto('/build/agents', { waitUntil: 'domcontentloaded' })

  const counted = async (label: string) =>
    page.locator('.subnav .sl', { hasText: label }).locator('.ct').textContent()

  await expect(page.locator('.subnav .sl', { hasText: 'Agents' }).locator('.ct')).toBeVisible()
  expect(await counted('Agents')).toBe('2')
  expect(await counted('Workflows')).toBe('3')
  expect(await counted('Knowledge')).toBe('3')
  // Only installed plugins are counted, matching what the page lists.
  expect(await counted('Plugins')).toBe('4')
  expect(await counted('Models')).toBe('6')
})

test('side panel lists recently edited build objects', async ({ page }) => {
  await page.goto('/build/agents', { waitUntil: 'domcontentloaded' })

  const recents = page.locator('.subnav .sub-mini')
  await expect(recents).toHaveCount(3)
  // Newest first across agents, workflows and knowledge together.
  await expect(recents.first()).toContainText('agent')
})

test('side panel surfaces the execute queue from the task summary', async ({ page }) => {
  await json(page, '**/api/v1/tasks/workbench**', {
    summary: {
      total_tasks: 14,
      waiting_approval: 2,
      failed: 1,
      waiting_input: 0,
      long_running: 0,
      running: 3,
      today_created: 9,
      today_completed: 6,
      updated_at: NOW,
    },
    tabs: { all: 14, running: 3, waiting_approval: 2, failed: 1 },
    items: [],
    next_page_token: null,
    page_size: 1,
  })

  await page.goto('/execute/tasks', { waitUntil: 'domcontentloaded' })

  const queue = page.locator('.subnav .sub-note')
  await expect(queue.filter({ hasText: 'Processing' }).locator('.ct')).toHaveText('3')
  await expect(queue.filter({ hasText: 'Awaiting approval' }).locator('.ct')).toHaveText('2')
  await expect(queue.filter({ hasText: 'Failed' }).locator('.ct')).toHaveText('1')

  // Awaiting approval routes to the approvals queue, not back to tasks.
  await queue.filter({ hasText: 'Awaiting approval' }).click()
  await expect(page).toHaveURL(/\/govern\/approvals/)
})

test('the queue tile reports depth and age from the task summary', async ({ page }) => {
  await json(page, '**/api/v1/tasks/workbench**', {
    summary: {
      total_tasks: 14,
      waiting_approval: 2,
      failed: 1,
      waiting_input: 0,
      long_running: 0,
      running: 3,
      today_created: 9,
      today_completed: 6,
      queued: 3,
      oldest_queued_seconds: 260,
      updated_at: NOW,
    },
    tabs: { all: 14, running: 3, waiting_approval: 2, failed: 1 },
    items: [],
    next_page_token: null,
    page_size: 1,
  })

  await page.goto('/execute/tasks', { waitUntil: 'domcontentloaded' })

  const tile = page.locator('.tile').filter({ hasText: 'Queued' })
  await expect(tile).toContainText('3')
  await expect(tile).toContainText('oldest 4m in queue')
})

test('an empty queue says so rather than reporting an age of zero', async ({ page }) => {
  await json(page, '**/api/v1/tasks/workbench**', {
    summary: {
      total_tasks: 14,
      waiting_approval: 0,
      failed: 0,
      waiting_input: 0,
      long_running: 0,
      running: 0,
      today_created: 0,
      today_completed: 0,
      queued: 0,
      oldest_queued_seconds: null,
      updated_at: NOW,
    },
    tabs: { all: 14 },
    items: [],
    next_page_token: null,
    page_size: 1,
  })

  await page.goto('/execute/tasks', { waitUntil: 'domcontentloaded' })

  await expect(page.locator('.tile').filter({ hasText: 'Queued' })).toContainText(
    'nothing waiting',
  )
})

test('side panel survives a workbench response with no summary', async ({ page }) => {
  // A partial body must cost one badge, not the whole console: the side panel
  // wraps every screen, so an unguarded read here takes the app down.
  await json(page, '**/api/v1/agents/workbench**', { items: [], page_size: 1 })
  await json(page, '**/api/v1/workflows/workbench**', { items: [], page_size: 1 })

  await page.goto('/build/agents', { waitUntil: 'domcontentloaded' })

  await expect(page.getByRole('heading', { name: 'Agents' })).toBeVisible()
  await expect(page.locator('.subnav .sl', { hasText: 'Agents' }).locator('.ct')).toHaveCount(0)
  // The pillars whose responses were intact still report.
  await expect(page.locator('.subnav .sl', { hasText: 'Knowledge' }).locator('.ct')).toHaveText('3')
})

test('side panel omits a count it could not load rather than guessing', async ({ page }) => {
  await page.route('**/api/v1/agents/workbench**', (route) => route.abort())
  await page.goto('/build/agents', { waitUntil: 'domcontentloaded' })

  await expect(page.locator('.subnav .sl', { hasText: 'Workflows' }).locator('.ct')).toBeVisible()
  await expect(page.locator('.subnav .sl', { hasText: 'Agents' }).locator('.ct')).toHaveCount(0)
})

test('workflow list renders workbench rows and opens the builder', async ({ page }) => {
  await page.goto('/build/workflows', { waitUntil: 'domcontentloaded' })

  await expect(page.getByText('ticket-escalation').first()).toBeVisible()
  // Tiles come from the workbench summary, not from row arithmetic.
  await expect(page.getByText('2,148')).toBeVisible()
  await expect(page.getByText('98.4%')).toBeVisible()

  // The node count and the outcome strip come straight from the row: five
  // outcomes fill the right of the 28 slots, the failed run as its own slot.
  await expect(page.getByRole('cell', { name: '7', exact: true })).toBeVisible()
  const strip = page.locator('.hist').first()
  await expect(strip.locator('i')).toHaveCount(28)
  await expect(strip.locator('i.e')).toHaveCount(23)
  await expect(strip.locator('i.f')).toHaveCount(1)
  await expect(strip.locator('i.d')).toHaveCount(1)

  await page.getByText('docs-nightly-sync').first().click()
  await expect(page).toHaveURL(/\/build\/workflows\/docs-nightly-sync/)
})

test('workflow publish tab lists only versions awaiting publication', async ({ page }) => {
  await page.goto('/build/workflows', { waitUntil: 'domcontentloaded' })

  await page.getByRole('tab', { name: /Publish/ }).click()
  await expect(page.getByText('docs-nightly-sync').first()).toBeVisible()
  await expect(page.getByText('churn-signal-scan')).toHaveCount(0)
})

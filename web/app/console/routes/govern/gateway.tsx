import { useMemo, useState } from 'react'

import {
  ConsoleButton,
  DataStateRow,
  FilterChip,
  KindChip,
  StatTile,
  StatTileGrid,
  Workbench,
  WorkbenchPanel,
  type ConsoleKind,
} from '../../components'
import { ClientEndpoints } from '../../components/client-endpoints'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '../../components/ui'
import { compactNumber, money, relativeTime } from '../../adapters/palette'
import { useConsoleNavigate } from '../../shell/use-console-navigate'
import { useQuery } from '@/hooks/use-query'
import { useTranslation } from '@/i18n'
import { queryKeys } from '@/lib/query-keys'
import { listApiKeys, type ApiKeyItem } from '@/services/api-key-service'
import { listBudgetStatuses } from '@/services/billing-service'
import { listWorkspaceMembers } from '@/services/identity-service'
import { listVirtualModels } from '@/services/provider-service'
import { listGatewayCallers, type GatewayCaller, type RunEntry } from '@/services/run-service'
import { useUserStore } from '@/stores/user'

type Range = '24h' | '7d' | '30d'
type EntryFilter = 'all' | RunEntry

const RANGE_MS: Record<Range, number> = {
  '24h': 24 * 3_600_000,
  '7d': 7 * 24 * 3_600_000,
  '30d': 30 * 24 * 3_600_000,
}
const ENTRIES: RunEntry[] = ['openai', 'anthropic', 'mcp', 'tools_api']

/** Entries are kinds of call: model calls and tool calls, never a status. */
const ENTRY_KIND: Record<RunEntry, ConsoleKind> = {
  openai: 'model',
  anthropic: 'model',
  mcp: 'tool',
  tools_api: 'tool',
}

/** Each currency on its own: amounts in different currencies never add up. */
function spend(amounts: Record<string, string> | undefined): string {
  const entries = Object.entries(amounts || {})
  if (entries.length === 0) return '—'
  return entries.map(([currency, amount]) => money(Number(amount), currency)).join(' · ')
}

function addAmounts(rows: GatewayCaller[]): Record<string, string> {
  const totals: Record<string, number> = {}
  for (const row of rows) {
    for (const [currency, amount] of Object.entries(row.charges?.amounts || {})) {
      totals[currency] = (totals[currency] || 0) + Number(amount)
    }
  }
  return Object.fromEntries(Object.entries(totals).map(([currency, value]) => [currency, String(value)]))
}

/**
 * Govern › Gateway: the outside view of the workspace. External agents call
 * through four entries; this page counts who called through each, links every
 * caller to its runs, and gathers what governs those calls (keys, virtual
 * models, budgets, policies, spend), which otherwise live on four pages.
 */
export default function ConsoleGateway() {
  const { t } = useTranslation()
  const navigate = useConsoleNavigate()
  const [range, setRange] = useState<Range>('7d')
  const [entry, setEntry] = useState<EntryFilter>('all')

  // The window is fixed when the range is picked, so a refetch counts the
  // same window the tiles describe.
  const since = useMemo(() => new Date(Date.now() - RANGE_MS[range]).toISOString(), [range])
  const workspaceId =
    useUserStore((state) => state.currentUser?.workspace_id) ||
    (typeof window === 'undefined' ? '' : localStorage.getItem('workspace_id') || '')

  const callersQuery = useQuery({
    queryKey: queryKeys.console('gateway', 'callers', since),
    queryFn: () => listGatewayCallers({ since }),
    options: { retry: false, refetchOnWindowFocus: false },
  })
  const keysQuery = useQuery({
    queryKey: queryKeys.console('gateway', 'api-keys'),
    queryFn: () => listApiKeys({ page_size: 100 }),
    options: { retry: false, refetchOnWindowFocus: false },
  })
  const membersQuery = useQuery({
    queryKey: queryKeys.console('gateway', 'members', workspaceId),
    queryFn: () => listWorkspaceMembers(workspaceId, { suppressErrorToast: true }),
    options: { enabled: Boolean(workspaceId), retry: false, refetchOnWindowFocus: false },
  })
  const modelsQuery = useQuery({
    queryKey: queryKeys.console('gateway', 'virtual-models'),
    queryFn: () => listVirtualModels({ suppressErrorToast: true }),
    options: { retry: false, refetchOnWindowFocus: false },
  })
  const budgetsQuery = useQuery({
    queryKey: queryKeys.console('gateway', 'budgets'),
    queryFn: () => listBudgetStatuses({ suppressErrorToast: true }),
    options: { retry: false, refetchOnWindowFocus: false },
  })

  const callers = callersQuery.data || []
  const shown = entry === 'all' ? callers : callers.filter((row) => row.entry === entry)
  const keys = new Map<string, ApiKeyItem>((keysQuery.data?.items || []).map((key) => [key.id, key]))
  const members = new Map((membersQuery.data || []).map((member) => [member.user_id, member]))
  const sum = (pick: (row: GatewayCaller) => number) => shown.reduce((total, row) => total + pick(row), 0)

  const activeKeys = (keysQuery.data?.items || []).filter((key) => key.status === 'active').length
  const budgets = (budgetsQuery.data || []).filter((status) => status.budget.status === 'active')
  const budgetAttention = budgets.filter((status) => (Number(status.percent) || 0) >= 80).length

  const callerCell = (row: GatewayCaller) => {
    if (row.api_key_id) {
      const key = keys.get(row.api_key_id)
      if (!key) {
        return (
          <>
            <span className="dim">{t('console.gateway.unknownKey')}</span>{' '}
            <span className="mono dimmer">{row.api_key_id}</span>
          </>
        )
      }
      return (
        <>
          {key.name} <span className="mono dimmer">{key.key_prefix}…</span>
          {key.status !== 'active' && <span className="dimmer"> · {t('console.gateway.revoked')}</span>}
        </>
      )
    }
    const member = row.user_id ? members.get(row.user_id) : undefined
    return (
      <>
        {member?.name || member?.email || row.user_id || '—'}{' '}
        <span className="dimmer">· {t('console.gateway.signedInUser')}</span>
      </>
    )
  }

  const runsLink = (row: GatewayCaller) => {
    const params = new URLSearchParams({ source: 'gateway', entry: row.entry, range })
    if (row.api_key_id) params.set('api_key_id', row.api_key_id)
    return `/observe/runs?${params.toString()}`
  }

  const governedBy = [
    {
      label: t('console.gateway.governedBy.keys'),
      value: keysQuery.data ? t('console.gateway.governedBy.keysValue', { active: activeKeys }) : '—',
      to: '/settings/api',
    },
    {
      label: t('console.gateway.governedBy.models'),
      value: modelsQuery.data
        ? t('console.gateway.governedBy.modelsValue', {
            count: modelsQuery.data.filter((model) => model.status === 'active').length,
          })
        : '—',
      to: '/build/models?tab=virtual',
    },
    {
      label: t('console.gateway.governedBy.budgets'),
      value: budgetsQuery.data
        ? t('console.gateway.governedBy.budgetsValue', { count: budgets.length, attention: budgetAttention })
        : '—',
      to: '/govern/budgets',
    },
    {
      label: t('console.gateway.governedBy.policies'),
      value: t('console.gateway.governedBy.policiesValue'),
      to: '/govern/policies',
    },
    {
      label: t('console.gateway.governedBy.spend'),
      value: t('console.gateway.governedBy.spendValue'),
      to: '/observe/costs?source=gateway',
    },
  ]

  return (
    <Workbench
      title={t('console.gateway.title')}
      description={t('console.gateway.description')}
      actions={
        <ConsoleButton onClick={() => navigate('/settings/api')}>{t('console.gateway.manageKeys')}</ConsoleButton>
      }
      tiles={
        <StatTileGrid>
          <StatTile
            label={t('console.gateway.tiles.calls')}
            value={callersQuery.data ? compactNumber(sum((row) => row.runs)) : '—'}
            na={!callersQuery.data}
            sub={
              <span className="mono dimmer">
                {t('console.gateway.tiles.callsSub', {
                  failed: sum((row) => row.failed),
                  waiting: sum((row) => row.waiting_approval),
                })}
              </span>
            }
          />
          <StatTile
            label={t('console.gateway.tiles.callers')}
            value={callersQuery.data ? String(shown.length) : '—'}
            na={!callersQuery.data}
            sub={
              <span className="mono dimmer">
                {t('console.gateway.tiles.callersSub', {
                  keys: shown.filter((row) => row.api_key_id).length,
                  users: shown.filter((row) => !row.api_key_id).length,
                })}
              </span>
            }
          />
          <StatTile
            label={t('console.gateway.tiles.refused')}
            value={callersQuery.data ? compactNumber(sum((row) => row.refused)) : '—'}
            na={!callersQuery.data}
            sub={<span className="mono dimmer">{t('console.gateway.tiles.refusedSub')}</span>}
          />
          <StatTile
            label={t('console.gateway.tiles.spend')}
            value={callersQuery.data ? spend(addAmounts(shown)) : '—'}
            na={!callersQuery.data}
            sub={<span className="mono dimmer">{t('console.gateway.tiles.spendSub')}</span>}
          />
        </StatTileGrid>
      }
      filters={
        <>
          {(['all', ...ENTRIES] as EntryFilter[]).map((value) => (
            <FilterChip
              key={value}
              active={entry === value}
              count={value === 'all' ? callers.length : callers.filter((row) => row.entry === value).length}
              onClick={() => setEntry(value)}
            >
              {t(`console.gateway.entries.${value}`)}
            </FilterChip>
          ))}
          <span style={{ flex: 1 }} />
          {(Object.keys(RANGE_MS) as Range[]).map((value) => (
            <FilterChip key={value} active={range === value} onClick={() => setRange(value)}>
              {t(`console.gateway.ranges.${value}`)}
            </FilterChip>
          ))}
        </>
      }
    >
      <WorkbenchPanel>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>{t('console.gateway.columns.caller')}</TableHead>
              <TableHead>{t('console.gateway.columns.entry')}</TableHead>
              <TableHead className="num">{t('console.gateway.columns.calls')}</TableHead>
              <TableHead className="num">{t('console.gateway.columns.failed')}</TableHead>
              <TableHead className="num">{t('console.gateway.columns.refused')}</TableHead>
              <TableHead className="num">{t('console.gateway.columns.waiting')}</TableHead>
              <TableHead className="num">{t('console.gateway.columns.sessions')}</TableHead>
              <TableHead className="num">{t('console.gateway.columns.spend')}</TableHead>
              <TableHead className="num">{t('console.gateway.columns.lastCall')}</TableHead>
              <TableHead className="num" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {shown.length === 0 ? (
              <DataStateRow
                colSpan={10}
                isPending={callersQuery.isPending}
                isError={callersQuery.isError}
                emptyLabel={t('console.gateway.empty')}
              />
            ) : (
              shown.map((row) => (
                <TableRow
                  key={`${row.entry}:${row.api_key_id || row.user_id}`}
                  data-testid="gateway-caller-row"
                >
                  <TableCell>{callerCell(row)}</TableCell>
                  <TableCell>
                    <KindChip kind={ENTRY_KIND[row.entry]} label={t(`console.gateway.entryLabels.${row.entry}`)} />
                  </TableCell>
                  <TableCell className="num">{compactNumber(row.runs)}</TableCell>
                  <TableCell className="num">
                    <span style={row.failed ? { color: 'var(--danger-foreground)' } : undefined}>
                      {compactNumber(row.failed)}
                    </span>
                  </TableCell>
                  <TableCell className="num">
                    <span style={row.refused ? { color: 'var(--warning-foreground)' } : undefined}>
                      {compactNumber(row.refused)}
                    </span>
                  </TableCell>
                  <TableCell className="num dim">{compactNumber(row.waiting_approval)}</TableCell>
                  <TableCell className="num dim">{compactNumber(row.sessions)}</TableCell>
                  <TableCell className="num">{spend(row.charges?.amounts)}</TableCell>
                  <TableCell className="num dimmer">{relativeTime(row.last_seen_at)}</TableCell>
                  <TableCell className="num">
                    <ConsoleButton variant="ghost" size="sm" onClick={() => navigate(runsLink(row))}>
                      {t('console.gateway.runs')}
                    </ConsoleButton>
                  </TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </WorkbenchPanel>

      <div className="panel" style={{ marginTop: 14 }}>
        <div className="panel-head">
          <h2>{t('console.gateway.governedBy.title')}</h2>
          <span className="hint">{t('console.gateway.governedBy.hint')}</span>
        </div>
        {governedBy.map((item, index) => (
          <a
            key={item.to}
            href={item.to}
            onClick={(event) => {
              event.preventDefault()
              navigate(item.to)
            }}
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'baseline',
              columnGap: 14,
              rowGap: 2,
              padding: '9px 14px',
              fontSize: 12.5,
              color: 'inherit',
              textDecoration: 'none',
              borderBottom: index < governedBy.length - 1 ? '1px solid var(--border)' : undefined,
            }}
          >
            <span style={{ flex: '0 0 150px', fontWeight: 500 }}>{item.label}</span>
            <span className="dim" style={{ flex: '1 1 220px', minWidth: 0 }}>
              {item.value}
            </span>
          </a>
        ))}
      </div>

      <ClientEndpoints />
    </Workbench>
  )
}

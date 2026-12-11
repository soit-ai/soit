import { Link } from 'react-router'
import { StatTile, StatusChip } from '../../components'
import { useDiagnosticsQuery, useMembersQuery, useSettingsIdentity } from './shared'
import { useQuery } from '@/hooks/use-query'
import { useTranslation } from '@/i18n'
import type { TFunction } from '@/i18n/types'
import { listBudgetStatuses, type BudgetStatus } from '@/services/billing-service'
import type { EditionDiagnostic } from '@/services/diagnostics-service'
import { queryKeys } from '@/lib/query-keys'

/** Budget amounts arrive as fixed-point decimal strings ("612.400000"). */
function formatAmount(value: string, currency: string): string {
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return `${value} ${currency}`
  return `${parsed.toLocaleString('en-US', { maximumFractionDigits: 2 })} ${currency}`
}

function capitalize(value: string): string {
  return value.charAt(0).toUpperCase() + value.slice(1)
}

/** What the licence grants, for the billing tiles: a Community deployment
 *  needs none, and an Enterprise one shows how long its licence has left. */
function licenceLine(edition: EditionDiagnostic | undefined, t: TFunction): string {
  if (!edition) return t('console.common.loading')
  if (edition.license_status === 'active') {
    return t('console.settings.billingPane.seatsLicensed', {
      license: edition.license_id,
      days: edition.days_left ?? 0,
    })
  }
  if (edition.license_status === 'absent') return t('console.settings.billingPane.editionCommunity')
  return t('console.settings.billingPane.editionUnlicensed', { reason: edition.reason ?? edition.license_status })
}

/** Seats are the workspace's members: a licence carries no seat cap. */
function seatsLine(edition: EditionDiagnostic | undefined, t: TFunction): string {
  if (edition?.license_status === 'active') return licenceLine(edition, t)
  return t('console.settings.billingPane.seatsCommunity')
}

/**
 * Edition and seats read the licence the runtime reports and the member
 * list; spend reads the workspace's budgets, which govern it in the currency
 * costs are recorded in. Invoicing and prepaid credit belong to SOIT Cloud,
 * so Community has neither.
 */
export function BillingPane() {
  const { t } = useTranslation()
  const { workspaceId } = useSettingsIdentity(true)
  const membersQuery = useMembersQuery(workspaceId)
  // Read from the cache only: the About pane is the one that fetches it.
  const diagnostics = useDiagnosticsQuery(false).data

  const budgetsQuery = useQuery({
    queryKey: queryKeys.console('settings', 'budget-statuses'),
    queryFn: () => listBudgetStatuses({ suppressErrorToast: true }),
    options: { retry: false, refetchOnWindowFocus: false },
  })

  const members = membersQuery.data || []
  const budgets: BudgetStatus[] = budgetsQuery.data || []
  const workspaceBudget = budgets.find(
    (status) => status.budget.scope_kind === 'workspace' && status.budget.status === 'active',
  )

  return (
    <>
      <div className="tiles cols-3">
        <StatTile
          label={t('console.settings.billingPane.edition')}
          value={diagnostics?.edition ? capitalize(diagnostics.edition.edition) : '—'}
          na={!diagnostics?.edition}
          sub={<span className="mono dimmer">{licenceLine(diagnostics?.edition, t)}</span>}
        />
        <StatTile
          label={t('console.settings.billingPane.seats')}
          value={membersQuery.data ? String(members.length) : '—'}
          na={!membersQuery.data}
          sub={<span className="mono dimmer">{seatsLine(diagnostics?.edition, t)}</span>}
        />
        <StatTile
          label={t('console.settings.billingPane.spend')}
          value={
            workspaceBudget
              ? formatAmount(workspaceBudget.spent, workspaceBudget.budget.currency)
              : '—'
          }
          na={!workspaceBudget}
          sub={
            <span className="mono dimmer">
              {workspaceBudget
                ? t(
                    workspaceBudget.budget.period === 'day'
                      ? 'console.settings.billingPane.spendOfDay'
                      : 'console.settings.billingPane.spendOfMonth',
                    {
                      amount: formatAmount(
                        workspaceBudget.budget.amount,
                        workspaceBudget.budget.currency,
                      ),
                    },
                  )
                : budgetsQuery.isPending
                  ? t('console.common.loading')
                  : t('console.settings.billingPane.spendNoBudget')}
            </span>
          }
        />
      </div>
      <div className="panel">
        <div className="panel-head">
          <h2>{t('console.settings.billingPane.budgets')}</h2>
          <span className="hint">
            <Link to="/govern/budgets">{t('console.settings.billingPane.budgetsHint')}</Link>
          </span>
        </div>
        <table>
          <thead>
            <tr>
              <th>{t('console.settings.billingPane.columns.name')}</th>
              <th>{t('console.settings.billingPane.columns.scope')}</th>
              <th className="num">{t('console.settings.billingPane.columns.spent')}</th>
              <th className="num">{t('console.settings.billingPane.columns.percent')}</th>
              <th>{t('console.settings.billingPane.columns.status')}</th>
            </tr>
          </thead>
          <tbody>
            {budgets.length === 0 ? (
              <tr>
                <td colSpan={5}>
                  <div className="empty-note">
                    {budgetsQuery.isPending
                      ? t('console.common.loading')
                      : budgetsQuery.isError
                        ? t('console.common.loadError')
                        : t('console.common.empty')}
                  </div>
                </td>
              </tr>
            ) : (
              budgets.map((status) => (
                <tr key={status.budget.id}>
                  <td>{status.budget.name}</td>
                  <td className="dim mono">
                    {status.budget.scope_id
                      ? `${status.budget.scope_kind}:${status.budget.scope_id}`
                      : status.budget.scope_kind}
                  </td>
                  <td className="num dim">
                    {formatAmount(status.spent, status.budget.currency)}
                  </td>
                  <td className="num dim">{Math.round(Number(status.percent) || 0)}%</td>
                  <td>
                    <StatusChip
                      status={status.budget.status === 'active' ? 'pass' : 'info'}
                      label={status.budget.status.toUpperCase()}
                    />
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
        <div className="pager">
          <span>{t('console.settings.billingPane.note')}</span>
        </div>
      </div>
    </>
  )
}

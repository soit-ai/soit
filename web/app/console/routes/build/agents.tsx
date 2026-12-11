import { useRef, useState } from 'react'

import { toast } from 'sonner'

import {
  ConsoleButton,
  ConsoleModal,
  ConsoleTabs,
  ConsoleToggle,
  DataStateNote,
  DataStateRow,
  FilterChip,
  FilterSearch,
  IconExport,
  IconPlus,
  Pager,
  StatTile,
  StatTileGrid,
  StatusChip,
  Workbench,
  WorkbenchPanel,
} from '../../components'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '../../components/ui'
import { useConsoleNavigate } from '../../shell/use-console-navigate'
import { catColor, compactNumber, latency, percent, relativeTime } from '../../adapters/palette'
import { usePageCursor } from '../../adapters/use-page-cursor'
import { useMutation, useQuery } from '@/hooks/use-query'
import { useTranslation } from '@/i18n'
import type { TranslationKey } from '@/i18n/types'
import { readDocumentFile } from '../../adapters/read-document-file'
import {
  createAgent,
  getAgentWorkbench,
  importAgentFile,
  listDraftsAwaitingReview,
  reviewAgentVersion,
  type AgentReviewAction,
  type AgentWorkbenchRow,
} from '@/services/agent-service'
import { requestErrorMessage } from '@/utils/request'
import { pressable } from '@/lib/pressable'
import { queryKeys } from '@/lib/query-keys'

/** The four values `AgentCreate.visibility` accepts server-side. */
const VISIBILITY_LABELS = {
  private: 'console.agents.visibility.private',
  workspace: 'console.agents.visibility.workspace',
  tenant: 'console.agents.visibility.tenant',
  public: 'console.agents.visibility.public',
} as const satisfies Record<string, TranslationKey>
type Visibility = keyof typeof VISIBILITY_LABELS

type AgentsTab = 'workbench' | 'library' | 'review' | 'exceptions' | 'recycle'
type CardFilter = 'all' | 'enabled' | 'paused'

const PAGE_SIZE = 50

// There is no agent marketplace, by decision, not omission: SOIT ships no
// catalogue or template registry. Publish review reads the review state
// drafts carry; every other tab reads agent-service.
export default function ConsoleAgents() {
  const { t } = useTranslation()
  const navigate = useConsoleNavigate()
  const [tab, setTab] = useState<AgentsTab>('workbench')
  const [filter, setFilter] = useState<CardFilter>('all')
  const [search, setSearch] = useState('')
  const [pausedOverride, setPausedOverride] = useState<Record<string, boolean>>({})

  const [creating, setCreating] = useState(false)
  const [form, setForm] = useState<{ name: string; description: string; visibility: Visibility }>({
    name: '',
    description: '',
    visibility: 'private',
  })

  // The workbench pages its agents; the summary tiles cover the whole
  // workspace whichever page is shown.
  const cursor = usePageCursor()
  const workbenchQuery = useQuery({
    queryKey: queryKeys.console('agents', 'workbench', cursor.pageToken),
    queryFn: () => getAgentWorkbench({ page_token: cursor.pageToken, page_size: PAGE_SIZE }),
    options: { retry: false, refetchOnWindowFocus: false },
  })

  const createMutation = useMutation({
    mutationKey: ['console', 'agents', 'create'],
    mutationFn: () =>
      createAgent({
        name: form.name.trim(),
        description: form.description.trim() || undefined,
        visibility: form.visibility,
      }),
    onSuccess: (agent) => {
      setCreating(false)
      setForm({ name: '', description: '', visibility: 'private' })
      // The new agent lands on the workbench, so the list behind the modal has
      // to be re-read even though we navigate away from it.
      void workbenchQuery.refetch()
      navigate(`/build/agents/${agent.id}`)
    },
    onError: (error: unknown) => {
      toast.error(requestErrorMessage(error, 'Failed to create the agent'))
    },
  })

  // Import takes the file `soit agent export` writes. The server validates it
  // as it would a hand-made version, so a missing binding is its refusal to
  // report, not something to pre-check here.
  const importInput = useRef<HTMLInputElement>(null)
  const importMutation = useMutation({
    mutationKey: ['console', 'agents', 'import'],
    mutationFn: async (file: File) => {
      let document: Record<string, unknown>
      try {
        document = await readDocumentFile(file)
      } catch {
        throw new Error(t('console.agents.importUnreadable'))
      }
      return importAgentFile(document, { suppressErrorToast: true })
    },
    onSuccess: (result) => {
      toast.success(t('console.agents.imported', { name: result.agent.name }))
      void workbenchQuery.refetch()
      navigate(`/build/agents/${result.agent.id}`)
    },
    onError: (error: unknown) => {
      toast.error(requestErrorMessage(error, t('console.agents.importFailed')))
    },
  })

  // Drafts somebody was asked to look at. A draft nobody requested review on
  // is work in progress, not a queue entry, so it is not listed here.
  const draftsQuery = useQuery({
    queryKey: queryKeys.console('agents', 'drafts-awaiting-review'),
    queryFn: () => listDraftsAwaitingReview({ limit: 50 }),
    options: { retry: false, refetchOnWindowFocus: false },
  })
  const drafts = Array.isArray(draftsQuery.data) ? draftsQuery.data : []

  const reviewMutation = useMutation<
    unknown,
    unknown,
    { row: { agent_id: string; version_id: string }; action: AgentReviewAction }
  >({
    mutationKey: ['console', 'agents', 'review'],
    mutationFn: ({ row, action }) =>
      reviewAgentVersion(row.agent_id, row.version_id, { action }, { suppressErrorToast: true }),
    onSuccess: () => void draftsQuery.refetch(),
    onError: (error: unknown) => {
      toast.error(requestErrorMessage(error, 'Failed to record the review'))
    },
  })

  const summary = workbenchQuery.data?.summary
  const rows = workbenchQuery.data?.items || []
  const isEnabled = (row: AgentWorkbenchRow) =>
    pausedOverride[row.id] ?? row.action_enabled

  const matchesSearch = (row: AgentWorkbenchRow) => {
    const query = search.trim().toLowerCase()
    if (!query) return true
    return [row.name, row.description, row.owner]
      .filter(Boolean)
      .some((value) => String(value).toLowerCase().includes(query))
  }

  const cards = rows.filter((row) => {
    if (filter === 'enabled' && !isEnabled(row)) return false
    if (filter === 'paused' && isEnabled(row)) return false
    return matchesSearch(row)
  })

  const exceptions = rows.filter((row) => row.recent_exception_count > 0)

  return (
    <Workbench
      title={t('console.agents.title')}
      description={t('console.agents.description')}
      actions={
        <>
          <input
            ref={importInput}
            type="file"
            accept=".yaml,.yml,.json,application/json,application/yaml,text/yaml"
            hidden
            onChange={(event) => {
              const file = event.target.files?.[0]
              event.target.value = ''
              if (file) importMutation.mutate(file)
            }}
          />
          <ConsoleButton
            title={t('console.agents.importHint')}
            disabled={importMutation.isPending}
            onClick={() => importInput.current?.click()}
          >
            <IconExport />
            {t('console.agents.import')}
          </ConsoleButton>
          <ConsoleButton
            variant="primary"
            onClick={() => {
              setForm({ name: '', description: '', visibility: 'private' })
              setCreating(true)
            }}
          >
            <IconPlus />
            {t('console.agents.newAgent')}
          </ConsoleButton>
        </>
      }
      tiles={
        <StatTileGrid>
          <StatTile
            label={t('console.agents.tiles.agents')}
            value={summary ? compactNumber(summary.total_agents) : '—'}
            na={!summary}
            sub={
              <span className="mono dimmer">
                {summary
                  ? `${summary.running_agents} running · ${summary.configured_agents} configured`
                  : t('console.common.loading')}
              </span>
            }
          />
          <StatTile
            label={t('console.agents.tiles.runs')}
            value={summary ? compactNumber(summary.today_calls) : '—'}
            na={!summary}
            sub={<span className="mono dimmer">{t('console.tileSubs.today')}</span>}
          />
          <StatTile
            label={t('console.agents.tiles.pass')}
            value={summary ? percent(summary.success_rate) : '—'}
            na={!summary}
            sub={<span className="mono dimmer">p50 {latency(summary?.avg_latency_ms)}</span>}
          />
          <StatTile
            label={t('console.agents.tiles.attention')}
            value={summary ? String(summary.pending_exceptions) : '—'}
            na={!summary}
            sub={<span className="mono dimmer">{t('console.tileSubs.pendingExceptions')}</span>}
          />
        </StatTileGrid>
      }
      tabs={
        <ConsoleTabs
          items={[
            { id: 'workbench', label: t('console.agents.tabs.workbench') },
            { id: 'library', label: t('console.agents.tabs.library'), count: rows.length },
            { id: 'review', label: t('console.agents.tabs.review'), count: drafts.length },
            {
              id: 'exceptions',
              label: t('console.agents.tabs.exceptions'),
              count: exceptions.length,
            },
            { id: 'recycle', label: t('console.agents.tabs.recycle') },
          ]}
          value={tab}
          onChange={setTab}
        />
      }
      filters={
        tab === 'workbench' ? (
          <>
            {(
              [
                ['all', t('console.agents.filters.all'), rows.length],
                ['enabled', t('console.agents.filters.enabled'), rows.filter(isEnabled).length],
                [
                  'paused',
                  t('console.agents.filters.paused'),
                  rows.filter((row) => !isEnabled(row)).length,
                ],
              ] as const
            ).map(([value, label, count]) => (
              <FilterChip key={value} active={filter === value} count={count} onClick={() => setFilter(value)}>
                {label}
              </FilterChip>
            ))}
            <FilterChip>{t('console.agents.filters.triggerAny')}</FilterChip>
            <FilterChip>{t('console.agents.filters.modelAny')}</FilterChip>
            <FilterSearch
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder={t('console.agents.filters.searchPlaceholder')}
            />
          </>
        ) : undefined
      }
    >
      {tab === 'workbench' &&
        (cards.length === 0 ? (
          <WorkbenchPanel>
            <DataStateNote
              isPending={workbenchQuery.isPending}
              isError={workbenchQuery.isError}
              emptyLabel={t('console.agents.empty')}
            />
          </WorkbenchPanel>
        ) : (
          <div className="cards">
            {cards.map((card) => (
              <div key={card.id} className="acard">
                <div className="acard-top">
                  <span
                    className="aavatar"
                    style={{ '--c': catColor(card.id) } as React.CSSProperties}
                  />
                  <span>
                    <b
                      className="cursor-pointer"
                      {...pressable(() => navigate(`/build/agents/${card.id}`))}
                    >
                      {card.name}
                    </b>
                    <span className="mono">
                      {card.capabilities.map((capability) => capability.label).join(' · ') ||
                        card.status}
                    </span>
                  </span>
                </div>
                <p>{card.description || '—'}</p>
                <div className="acard-stats">
                  <span>
                    <b>{compactNumber(card.today_calls)}</b>
                    {t('console.agents.card.runs')}
                  </span>
                  <span>
                    <b>{percent(card.success_rate)}</b>
                    {t('console.agents.card.pass')}
                  </span>
                  <span>
                    <b>{latency(card.avg_latency_ms)}</b>
                    {t('console.agents.card.latency')}
                  </span>
                </div>
                <div className="acard-foot">
                  <ConsoleToggle
                    on={isEnabled(card)}
                    label={card.name}
                    onChange={(next) =>
                      setPausedOverride((state) => ({ ...state, [card.id]: next }))
                    }
                  />
                  <span className="dim" style={{ fontSize: 11.5 }}>
                    {isEnabled(card) ? t('console.status.enabled') : t('console.status.paused')}
                  </span>
                  <span className="spacer" />
                  <span className="mono dimmer" style={{ fontSize: 10.5 }}>
                    {t('console.agents.card.lastRun')} {relativeTime(card.last_run_at)}
                  </span>
                </div>
              </div>
            ))}
          </div>
        ))}

      {tab === 'library' && (
        <WorkbenchPanel className="mt-3.5">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t('console.agents.columns.agent')}</TableHead>
                <TableHead>{t('console.agents.columns.version')}</TableHead>
                <TableHead>{t('console.agents.columns.capabilities')}</TableHead>
                <TableHead>{t('console.agents.columns.owner')}</TableHead>
                <TableHead className="num">{t('console.agents.columns.runs')}</TableHead>
                <TableHead className="num">{t('console.agents.columns.updated')}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.filter(matchesSearch).length === 0 ? (
                <DataStateRow
                  colSpan={6}
                  isPending={workbenchQuery.isPending}
                  isError={workbenchQuery.isError}
                  emptyLabel={t('console.agents.empty')}
                />
              ) : (
                rows.filter(matchesSearch).map((row) => (
                  <TableRow
                    key={row.id}
                    className="rowlink cursor-pointer"
                    onClick={() => navigate(`/build/agents/${row.id}`)}
                  >
                    <TableCell>
                      <span className="idm" style={{ '--c': catColor(row.id) } as React.CSSProperties}>
                        <i />
                        {row.name}
                      </span>
                    </TableCell>
                    <TableCell className="mono dim">{row.status}</TableCell>
                    <TableCell>
                      <span className="scopes">
                        {row.capabilities.map((capability) => (
                          <span key={`${capability.type}:${capability.label}`} className="chip">
                            {capability.label}
                          </span>
                        ))}
                      </span>
                    </TableCell>
                    <TableCell className="dim">{row.owner || '—'}</TableCell>
                    <TableCell className="num dim">{compactNumber(row.today_calls)}</TableCell>
                    <TableCell className="num dimmer">{relativeTime(row.updated_at)}</TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </WorkbenchPanel>
      )}

      {(tab === 'workbench' || tab === 'library') &&
        (cursor.hasPrevious || workbenchQuery.data?.next_page_token) && (
          <Pager
            className="mt-3.5"
            summary={t('console.common.pageFilterNote')}
            onPrev={cursor.prev}
            onNext={() => cursor.next(workbenchQuery.data?.next_page_token)}
            prevDisabled={!cursor.hasPrevious}
            nextDisabled={!workbenchQuery.data?.next_page_token}
            prevLabel={t('console.runs.prev')}
            nextLabel={t('console.runs.next')}
          />
        )}

      {tab === 'review' && (
        <WorkbenchPanel className="mt-3.5">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t('console.agents.columns.agent')}</TableHead>
                <TableHead>{t('console.agents.columns.change')}</TableHead>
                <TableHead>{t('console.agents.columns.requestedBy')}</TableHead>
                <TableHead className="num">{t('console.agents.columns.waiting')}</TableHead>
                <TableHead className="num" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {drafts.length === 0 ? (
                <DataStateRow
                  colSpan={5}
                  isPending={draftsQuery.isPending}
                  isError={draftsQuery.isError}
                />
              ) : (
                drafts.map((row) => (
                  <TableRow key={row.version_id}>
                    <TableCell>
                      <span
                        className="idm"
                        style={{ '--c': catColor(row.agent_id) } as React.CSSProperties}
                      >
                        <i />
                        {row.agent_name || row.agent_id}
                      </span>
                    </TableCell>
                    <TableCell className="dim">
                      v{row.version}
                      {row.review_note ? ` · ${row.review_note}` : ''}
                    </TableCell>
                    <TableCell className="dim">{row.review_requested_by || '—'}</TableCell>
                    <TableCell className="num dim">
                      {row.review_requested_at ? relativeTime(row.review_requested_at) : '—'}
                    </TableCell>
                    <TableCell className="num">
                      <span style={{ display: 'inline-flex', gap: 6 }}>
                        <ConsoleButton
                          variant="primary"
                          size="sm"
                          disabled={reviewMutation.isPending}
                          onClick={() =>
                            reviewMutation.mutate({ row, action: 'approve' })
                          }
                        >
                          {t('console.approvals.approve')}
                        </ConsoleButton>
                        <ConsoleButton
                          size="sm"
                          disabled={reviewMutation.isPending}
                          onClick={() =>
                            reviewMutation.mutate({ row, action: 'request_changes' })
                          }
                        >
                          {t('console.approvals.reject')}
                        </ConsoleButton>
                        {/* The draft itself is the diff; the version page shows
                            what it changed. */}
                        <ConsoleButton
                          variant="ghost"
                          size="sm"
                          onClick={() => navigate(`/build/agents/${row.agent_id}`)}
                        >
                          {t('console.agents.diff')}
                        </ConsoleButton>
                      </span>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
          <Pager summary={t('console.agents.reviewNote')} />
        </WorkbenchPanel>
      )}

      {tab === 'exceptions' && (
        <WorkbenchPanel className="mt-3.5">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t('console.agents.columns.agent')}</TableHead>
                <TableHead>{t('console.agents.columns.exception')}</TableHead>
                <TableHead className="num">{t('console.agents.columns.failed')}</TableHead>
                <TableHead>{t('console.agents.columns.lastFailure')}</TableHead>
                <TableHead className="num" />
              </TableRow>
            </TableHeader>
            <TableBody>
              {exceptions.length === 0 ? (
                <DataStateRow
                  colSpan={5}
                  isPending={workbenchQuery.isPending}
                  isError={workbenchQuery.isError}
                  emptyLabel={t('console.agents.exceptionsEmpty')}
                />
              ) : (
                exceptions.map((row) => (
                  <TableRow key={row.id}>
                    <TableCell>
                      <span className="idm" style={{ '--c': catColor(row.id) } as React.CSSProperties}>
                        <i />
                        {row.name}
                      </span>
                    </TableCell>
                    <TableCell>
                      <StatusChip
                        status={row.status === 'abnormal' ? 'failed' : 'warn'}
                        label={row.status.toUpperCase()}
                      />{' '}
                      <span className="dim">{row.description || '—'}</span>
                    </TableCell>
                    <TableCell className="num dim">{row.recent_exception_count}</TableCell>
                    <TableCell className="dimmer">{relativeTime(row.last_run_at)}</TableCell>
                    <TableCell className="num">
                      <ConsoleButton
                        size="sm"
                        onClick={() => navigate(`/build/agents/${row.id}`)}
                      >
                        {t('console.agents.openAgent')}
                      </ConsoleButton>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </WorkbenchPanel>
      )}

      {/* Soft-deleted agents have no list endpoint; DELETE /agents/{id} only
          flips deleted_at. Show the retention promise rather than fixtures. */}
      {tab === 'recycle' && (
        <WorkbenchPanel className="mt-3.5">
          <div className="empty-note">
            {t('console.agents.recycleEmpty')}
            <span className="mono">{t('console.agents.recycleNote')}</span>
          </div>
        </WorkbenchPanel>
      )}

      {/* Only name, description and visibility exist on `AgentCreate`; the
          spec (model, prompt, grants) is a version, authored on the detail
          page once the agent record exists. */}
      <ConsoleModal
        open={creating}
        onOpenChange={setCreating}
        title={t('console.agents.createTitle')}
        note={t('console.agents.createNote')}
        confirmLabel={t('console.common.create')}
        confirmDisabled={!form.name.trim()}
        busy={createMutation.isPending}
        onConfirm={() => createMutation.mutate(undefined)}
      >
        <div className="mrow">
          <label htmlFor="agents-field-1">
            {t('console.agents.fields.name')}
            <small>{t('console.agents.fields.nameHint')}</small>
          </label>
          <input
            id="agents-field-1"
            className="input"
            value={form.name}
            onChange={(event) => setForm((state) => ({ ...state, name: event.target.value }))}
          />
        </div>
        <div className="mrow">
          <label htmlFor="agents-field-2">{t('console.agents.fields.description')}</label>
          <input
            id="agents-field-2"
            className="input"
            value={form.description}
            onChange={(event) =>
              setForm((state) => ({ ...state, description: event.target.value }))
            }
          />
        </div>
        <div className="mrow">
          <label htmlFor="agents-field-3">
            {t('console.agents.fields.visibility')}
            <small>{t('console.agents.fields.visibilityHint')}</small>
          </label>
          <select
            id="agents-field-3"
            className="input"
            value={form.visibility}
            onChange={(event) =>
              setForm((state) => ({ ...state, visibility: event.target.value as Visibility }))
            }
          >
            {(Object.keys(VISIBILITY_LABELS) as Visibility[]).map((value) => (
              <option key={value} value={value}>
                {t(VISIBILITY_LABELS[value])}
              </option>
            ))}
          </select>
        </div>
      </ConsoleModal>
    </Workbench>
  )
}

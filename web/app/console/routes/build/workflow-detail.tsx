import { Suspense, lazy, useMemo, useState } from 'react'

import { useParams } from 'react-router'
import { toast } from 'sonner'

import {
  Backlink,
  CodeBlock,
  ConsoleButton,
  ConsoleModal,
  DataStateNote,
  IconExport,
  StatusChip,
  WorkbenchPanel,
  runStatusToConsole,
} from '../../components'
import { useConsoleNavigate } from '../../shell/use-console-navigate'
import { money, relativeTime } from '../../adapters/palette'
import { useMutation, useQuery } from '@/hooks/use-query'
import { useTranslation } from '@/i18n'
import { requestErrorMessage } from '@/utils/request'
import { cn } from '@/lib/utils'
import { listRuns } from '@/services/run-service'
import {
  cancelRun,
  deleteWorkflow,
  failRun,
  getCurrentWorkflowVersionOrNull,
  getWorkflow,
  getWorkflowCapabilities,
  listWorkflowVersions,
  pauseRun,
  publishWorkflowVersion,
  replayRun,
  resumeRun,
  retryRun,
  updateWorkflow,
} from '@/services/workflow-service'
import { queryKeys } from '@/lib/query-keys'

type WfTab = 'build' | 'monitor' | 'publish' | 'settings'

/**
 * The Build tab hosts the real interactive editor (ReactFlow canvas, node
 * library, properties panel) shared with the legacy `/workflow/:id/build` page.
 * It is lazy so `@xyflow/react`, dagre and the node registry never reach the
 * console's initial JavaScript — the other three tabs load without them.
 */
const WorkflowBuilderCanvas = lazy(() => import('./workflow-builder-canvas'))

interface GraphNode {
  id: string
  type: string
  name: string
  params: Record<string, unknown>
  x: number
  y: number
}

interface GraphEdge {
  id: string
  from: string
  to: string
  condition?: string
}

/**
 * `graph_json` is the soit workflow spec: { name, description, policy, graph:
 * { nodes, edges } } where each node carries { id, type, name, params, ui:
 * { position } } and each edge { id, from, to, condition }.
 */
function readGraph(graphJson: Record<string, any> | undefined) {
  const graph = (graphJson?.graph ?? {}) as { nodes?: any[]; edges?: any[] }
  const nodes: GraphNode[] = (Array.isArray(graph.nodes) ? graph.nodes : []).map(
    (node: any, index: number) => ({
      id: String(node?.id ?? `node-${index}`),
      type: String(node?.type ?? '—'),
      name: String(node?.name ?? node?.id ?? '—'),
      params:
        node?.params && typeof node.params === 'object' ? (node.params as Record<string, unknown>) : {},
      x: Number(node?.ui?.position?.x) || 0,
      y: Number(node?.ui?.position?.y) || 0,
    }),
  )
  const edges: GraphEdge[] = (Array.isArray(graph.edges) ? graph.edges : [])
    .map((edge: any, index: number) => ({
      id: String(edge?.id ?? `edge-${index}`),
      from: String(edge?.from ?? ''),
      to: String(edge?.to ?? ''),
      condition: typeof edge?.condition === 'string' ? edge.condition : undefined,
    }))
    .filter((edge) => edge.from && edge.to)
  return { nodes, edges }
}

function paramString(params: Record<string, unknown>, key: string): string {
  const value = params[key]
  if (value == null) return ''
  return typeof value === 'string' ? value : String(value)
}

function formatDuration(ms?: number | null): string {
  if (ms == null) return '—'
  if (ms >= 60_000) return `${(ms / 60_000).toFixed(1)}m`
  return `${(ms / 1000).toFixed(1)}s`
}

/** The run record carries its priced total as a decimal string. */
function formatRunCost(amount?: string | null, currency?: string | null): string {
  if (amount == null) return '—'
  const value = Number(amount)
  return Number.isFinite(value) ? money(value, currency) : '—'
}

function formatStarted(iso?: string | null): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  return `${date.toISOString().slice(11, 19)}Z`
}

// Everything on this page reads workflow-service (/workflows/{id},
// /version/current, /versions, /capabilities) and run-service (/runs, whose
// rows carry each run's cost). There is no publish-validation or legacy-node
// migration-target endpoint, so those two buttons are disabled and say so.
export default function ConsoleWorkflowDetail() {
  const { t } = useTranslation()
  const { id } = useParams<{ id: string }>()
  const navigate = useConsoleNavigate()
  const [tab, setTab] = useState<WfTab>('build')

  const workflowId = id && id !== 'new' && id !== 'new-draft' ? id : undefined
  const enabled = Boolean(workflowId)

  const workflowQuery = useQuery({
    queryKey: queryKeys.console('workflow', workflowId),
    queryFn: () => getWorkflow(workflowId as string),
    options: { retry: false, refetchOnWindowFocus: false, enabled },
  })
  const versionQuery = useQuery({
    queryKey: queryKeys.console('workflow', workflowId, 'version', 'current'),
    queryFn: () => getCurrentWorkflowVersionOrNull(workflowId as string),
    options: { retry: false, refetchOnWindowFocus: false, enabled },
  })
  const versionsQuery = useQuery({
    queryKey: queryKeys.console('workflow', workflowId, 'versions'),
    queryFn: () => listWorkflowVersions(workflowId as string, { page_size: 20 }),
    options: { retry: false, refetchOnWindowFocus: false, enabled },
  })
  const capabilitiesQuery = useQuery({
    queryKey: queryKeys.console('workflow', 'capabilities'),
    queryFn: getWorkflowCapabilities,
    options: { retry: false, refetchOnWindowFocus: false, staleTime: 5 * 60 * 1000 },
  })
  const runsQuery = useQuery({
    queryKey: queryKeys.console('workflow', workflowId, 'runs'),
    queryFn: () =>
      listRuns({
        mode: 'workflow',
        subject_kind: 'workflow',
        subject_id: workflowId,
        include_observe_summary: true,
        page_size: 20,
      }),
    options: { retry: false, refetchOnWindowFocus: false, enabled },
  })

  const workflow = workflowQuery.data
  const spec = versionQuery.data?.graph_json as Record<string, any> | undefined
  const { nodes, edges } = useMemo(() => readGraph(spec), [spec])

  const legacyTypes = useMemo(
    () => new Set(capabilitiesQuery.data?.compatibility_node_types || []),
    [capabilitiesQuery.data],
  )
  const legacyNodes = nodes.filter((node) => legacyTypes.has(node.type))

  // Versions carry no ordinal; derive a stable v1..vN from creation order so the
  // publish rail reads like the prototype's version ladder.
  const versions = versionsQuery.data?.items || []
  const orderedVersions = useMemo(
    () => [...versions].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at)),
    [versions],
  )
  const ordinalById = useMemo(
    () => new Map(orderedVersions.map((version, index) => [version.id, index + 1])),
    [orderedVersions],
  )
  const versionRail = [...orderedVersions].reverse()

  const publishedVersionId = workflow?.published_version_id || null
  const currentVersionId = workflow?.current_version_id || null
  const publishedOrdinal = publishedVersionId ? ordinalById.get(publishedVersionId) : undefined
  const currentOrdinal = currentVersionId ? ordinalById.get(currentVersionId) : undefined
  const hasDraftChanges = Boolean(
    currentVersionId && publishedVersionId && currentVersionId !== publishedVersionId,
  )

  const name = workflow?.name || workflowId || '—'

  // Run controls act on a workflow run, not the workflow. The runtime decides
  // what a given status permits, so each button is gated on the status the run
  // actually reports rather than offered unconditionally.
  const [confirming, setConfirming] = useState<
    { action: 'cancel' | 'retry' | 'replay' | 'fail'; runId: string } | null
  >(null)

  const afterControl = () => {
    setConfirming(null)
    void runsQuery.refetch()
  }
  const onControlError = (fallback: string) => (error: unknown) => {
    toast.error(requestErrorMessage(error, fallback))
  }

  const pauseMutation = useMutation({
    mutationKey: ['console', 'workflow', 'run', 'pause'],
    mutationFn: (runId: string) => pauseRun(workflowId as string, runId),
    onSuccess: afterControl,
    onError: onControlError('Failed to pause the run'),
  })
  const resumeMutation = useMutation({
    mutationKey: ['console', 'workflow', 'run', 'resume'],
    mutationFn: (runId: string) => resumeRun(workflowId as string, runId),
    onSuccess: afterControl,
    onError: onControlError('Failed to resume the run'),
  })
  const cancelMutation = useMutation({
    mutationKey: ['console', 'workflow', 'run', 'cancel'],
    mutationFn: (runId: string) => cancelRun(workflowId as string, runId),
    onSuccess: afterControl,
    onError: onControlError('Failed to cancel the run'),
  })
  const retryMutation = useMutation({
    mutationKey: ['console', 'workflow', 'run', 'retry'],
    mutationFn: (runId: string) => retryRun(workflowId as string, runId),
    onSuccess: afterControl,
    onError: onControlError('Failed to retry the run'),
  })
  const failMutation = useMutation({
    mutationKey: ['console', 'workflow', 'run', 'fail'],
    mutationFn: (runId: string) => failRun(workflowId as string, runId),
    onSuccess: afterControl,
    onError: onControlError('Failed to mark the run failed'),
  })
  const replayMutation = useMutation({
    mutationKey: ['console', 'workflow', 'run', 'replay'],
    mutationFn: (runId: string) => replayRun(workflowId as string, runId),
    onSuccess: afterControl,
    onError: onControlError('Failed to replay the run'),
  })

  const controlPending =
    pauseMutation.isPending ||
    resumeMutation.isPending ||
    cancelMutation.isPending ||
    retryMutation.isPending ||
    failMutation.isPending ||
    replayMutation.isPending

  // Publishing promotes whatever version is current, as the list page does.
  const [publishOpen, setPublishOpen] = useState(false)
  const publishMutation = useMutation({
    mutationKey: ['console', 'workflow', 'publish'],
    mutationFn: () => publishWorkflowVersion(workflowId as string, currentVersionId as string),
    onSuccess: () => {
      setPublishOpen(false)
      toast.success(
        t('console.wfDetail.published', { version: currentOrdinal ? `v${currentOrdinal}` : '' }),
      )
      void workflowQuery.refetch()
      void versionsQuery.refetch()
    },
    onError: onControlError(t('console.wfDetail.publishFailed')),
  })
  const canPublish = Boolean(currentVersionId) && currentVersionId !== publishedVersionId

  // Name and description are workflow columns; the rest of the settings tab
  // is read from metadata_json, which nothing here writes.
  const [settingsDraft, setSettingsDraft] = useState<{ name: string; description: string } | null>(
    null,
  )
  const settingsName = settingsDraft?.name ?? workflow?.name ?? ''
  const settingsDescription =
    settingsDraft?.description ?? workflow?.description ?? workflow?.summary ?? ''
  const saveSettingsMutation = useMutation({
    mutationKey: ['console', 'workflow', 'settings'],
    mutationFn: () =>
      updateWorkflow(workflowId as string, {
        name: settingsName.trim(),
        description: settingsDescription,
      }),
    onSuccess: () => {
      setSettingsDraft(null)
      toast.success(t('console.wfDetail.saved'))
      void workflowQuery.refetch()
    },
    onError: onControlError(t('console.wfDetail.saveFailed')),
  })

  // DELETE /workflows/{id} archives: it stamps deleted_at and keeps the runs.
  const [archiveOpen, setArchiveOpen] = useState(false)
  const archiveMutation = useMutation({
    mutationKey: ['console', 'workflow', 'archive'],
    mutationFn: () => deleteWorkflow(workflowId as string, { suppressErrorToast: true }),
    onSuccess: () => {
      setArchiveOpen(false)
      navigate('/build/workflows')
    },
    onError: onControlError('Failed to archive the workflow'),
  })

  const confirmMutation =
    confirming?.action === 'cancel'
      ? cancelMutation
      : confirming?.action === 'retry'
        ? retryMutation
        : confirming?.action === 'fail'
          ? failMutation
          : replayMutation
  const runs = runsQuery.data?.items || []
  const policyBundle =
    paramString((spec?.policy as Record<string, unknown>) || {}, 'bundle') ||
    paramString((spec?.policy as Record<string, unknown>) || {}, 'version') ||
    '—'

  return (
    <>
      <Backlink to="/build/workflows">{t('console.wfDetail.back')}</Backlink>

      <div className="rd-head">
        <h1 style={{ fontFamily: 'var(--font-sans)' }}>{name}</h1>
        <span className="chip">
          <i style={{ background: 'var(--primary)' }} />
          {publishedOrdinal ? `v${publishedOrdinal} published` : 'unpublished'}
        </span>
        {hasDraftChanges && <StatusChip status="warn" label="DRAFT CHANGES" />}
        <span className="spacer" />
        <ConsoleButton disabled title={t('console.common.notAvailable')}>
          {t('console.wfDetail.validate')}
        </ConsoleButton>
        <ConsoleButton
          variant="primary"
          disabled={!canPublish || publishMutation.isPending}
          onClick={() => setPublishOpen(true)}
        >
          <IconExport />
          {t('console.wfDetail.publish', {
            version: currentOrdinal ? `v${currentOrdinal}` : '',
          })}
        </ConsoleButton>
      </div>

      <div className="tabs">
        {(
          [
            ['build', t('console.wfDetail.tabs.build'), null],
            ['monitor', t('console.wfDetail.tabs.monitor'), '7d'],
            ['publish', t('console.wfDetail.tabs.publish'), null],
            ['settings', t('console.wfDetail.tabs.settings'), null],
          ] as const
        ).map(([value, label, count]) => (
          <button key={value} type="button" className={cn(tab === value && 'on')} onClick={() => setTab(value)}>
            {label}
            {count && <span className="mono">{count}</span>}
          </button>
        ))}
      </div>

      {tab === 'build' && (
        <>
          {/* Only shown when the current graph really does contain a node whose
              type is in /workflows/capabilities → compatibility_node_types. The
              migration target ("variable-assign@v2") has no endpoint. */}
          {legacyNodes.length > 0 && (
            <div className="warnbar">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                <path d="M12 3 2 21h20L12 3ZM12 10v5M12 18.5v.5" />
              </svg>
              <span>
                {t('console.wfDetail.warnbarPrefix', { count: legacyNodes.length })}{' '}
                <span className="mono">{legacyNodes[0].id}</span>{' '}
                {t('console.wfDetail.warnbar')} <span className="mono">variable-assign@v2</span>{' '}
                {t('console.wfDetail.warnbarSuffix')}
              </span>
              <ConsoleButton disabled title={t('console.common.notAvailable')}>
                {t('console.wfDetail.migrate')}
              </ConsoleButton>
            </div>
          )}
          {/* The real builder, shared with the legacy page: ReactFlow canvas,
              node library and node properties inside the prototype frame. */}
          <Suspense
            fallback={
              <div className="wfshell wfshell-live">
                <div className="panel palette" />
                <div className="canvas-wrap wfcanvas">
                  <DataStateNote isPending />
                </div>
                <div className="panel inspector" />
              </div>
            }
          >
            <WorkflowBuilderCanvas workflowId={workflowId} />
          </Suspense>
        </>
      )}

      {tab === 'monitor' && (
        <WorkbenchPanel
          title={t('console.wfDetail.monitorTitle', { name })}
          actions={
            <a
              className="more"
              href="/observe/runs"
              onClick={(event) => {
                event.preventDefault()
                navigate('/observe/runs')
              }}
            >
              {t('console.wfDetail.allRuns')}
            </a>
          }
        >
          <table>
            <thead>
              <tr>
                <th>Run</th>
                <th>Trigger</th>
                <th className="num">Steps</th>
                <th>Policy</th>
                <th className="num">Duration</th>
                <th className="num">Cost</th>
                <th>Status</th>
                <th className="num">Started</th>
                <th className="num" />
              </tr>
            </thead>
            <tbody>
              {runs.length === 0 ? (
                <tr>
                  <td colSpan={9}>
                    <DataStateNote isPending={runsQuery.isPending} isError={runsQuery.isError} />
                  </td>
                </tr>
              ) : (
                runs.map((run) => {
                  const warn = Boolean(run.error_code)
                  const audits = run.observe_summary?.audit_count
                  const policy = audits == null ? '—' : `${audits} audits`
                  return (
                    <tr key={run.id} className="rowlink" onClick={() => navigate(`/observe/runs/${run.id}`)}>
                      <td>
                        <span className="runid">{run.id}</span>
                      </td>
                      <td className="dim">{run.mode}</td>
                      <td className="num dim">{run.observe_summary?.step_count ?? '—'}</td>
                      <td>
                        <span className="mono" style={warn ? { color: 'var(--warning-foreground)' } : undefined}>
                          {warn ? policy : undefined}
                        </span>
                        {!warn && <span className="mono dimmer">{policy}</span>}
                      </td>
                      <td className="num dim">{formatDuration(run.duration_ms)}</td>
                      <td className="num dim">{formatRunCost(run.cost_amount, run.cost_currency)}</td>
                      <td>
                        <StatusChip status={runStatusToConsole(run.status)} />
                      </td>
                      <td className="num dimmer">{formatStarted(run.started_at)}</td>
                      <td className="num" onClick={(event) => event.stopPropagation()}>
                        <span style={{ display: 'inline-flex', gap: 6 }}>
                          {run.status === 'running' && (
                            <>
                              <ConsoleButton
                                variant="ghost"
                                size="sm"
                                disabled={controlPending}
                                onClick={() => pauseMutation.mutate(run.id)}
                              >
                                {t('console.wfDetail.runControls.pause')}
                              </ConsoleButton>
                              <ConsoleButton
                                variant="ghost"
                                size="sm"
                                style={{ color: 'var(--danger-foreground)' }}
                                disabled={controlPending}
                                onClick={() => setConfirming({ action: 'cancel', runId: run.id })}
                              >
                                {t('console.wfDetail.runControls.cancel')}
                              </ConsoleButton>
                              {/* A run the runtime has lost track of will never
                                  cancel cleanly; this closes it out. */}
                              <ConsoleButton
                                variant="ghost"
                                size="sm"
                                style={{ color: 'var(--danger-foreground)' }}
                                disabled={controlPending}
                                onClick={() => setConfirming({ action: 'fail', runId: run.id })}
                              >
                                {t('console.wfDetail.runControls.fail')}
                              </ConsoleButton>
                            </>
                          )}
                          {run.status === 'paused' && (
                            <ConsoleButton
                              size="sm"
                              disabled={controlPending}
                              onClick={() => resumeMutation.mutate(run.id)}
                            >
                              {t('console.wfDetail.runControls.resume')}
                            </ConsoleButton>
                          )}
                          {run.status === 'failed' && (
                            <ConsoleButton
                              size="sm"
                              disabled={controlPending}
                              onClick={() => setConfirming({ action: 'retry', runId: run.id })}
                            >
                              {t('console.wfDetail.runControls.retry')}
                            </ConsoleButton>
                          )}
                          {(run.status === 'succeeded' || run.status === 'failed') && (
                            <ConsoleButton
                              variant="ghost"
                              size="sm"
                              disabled={controlPending}
                              onClick={() => setConfirming({ action: 'replay', runId: run.id })}
                            >
                              {t('console.wfDetail.runControls.replay')}
                            </ConsoleButton>
                          )}
                        </span>
                      </td>
                    </tr>
                  )
                })
              )}
            </tbody>
          </table>
          <div className="pager">
            <span>{t('console.wfDetail.runControls.note')}</span>
          </div>
        </WorkbenchPanel>
      )}

      {tab === 'publish' && (
        <WorkbenchPanel title={t('console.wfDetail.versions')} hint={t('console.wfDetail.versionsHint')}>
          {versionRail.length === 0 ? (
            <DataStateNote isPending={versionsQuery.isPending} isError={versionsQuery.isError} />
          ) : (
            versionRail.map((version) => {
              const isPublished = version.id === publishedVersionId
              const isCurrent = version.id === currentVersionId
              return (
                <div key={version.id} className={cn('bundle', isPublished && 'on')}>
                  <b>
                    v{ordinalById.get(version.id)}{' '}
                    <StatusChip status={isPublished ? 'published' : isCurrent ? 'draft' : 'info'} />
                  </b>
                  <small>
                    {version.created_by || '—'} · {relativeTime(version.created_at)} · {version.id}
                  </small>
                </div>
              )
            })
          )}
          <CodeBlock
            style={{ borderRadius: '0 0 10px 10px' }}
            command={`soit workflow publish ${name}${currentOrdinal ? `@v${currentOrdinal}` : ''}`}
            output={`${nodes.length} nodes · ${edges.length} edges · runs switch on next trigger`}
          />
        </WorkbenchPanel>
      )}

      {tab === 'settings' && (
        <WorkbenchPanel title={t('console.wfDetail.settingsTitle')}>
          <div className="frow">
            <label htmlFor="wf-settings-name">{t('console.wfDetail.fields.name')}</label>
            <input
              id="wf-settings-name"
              className="input"
              value={settingsName}
              onChange={(event) =>
                setSettingsDraft({ name: event.target.value, description: settingsDescription })
              }
            />
          </div>
          <div className="frow">
            <label htmlFor="wf-settings-description">{t('console.wfDetail.fields.description')}</label>
            <input
              id="wf-settings-description"
              className="input"
              value={settingsDescription}
              onChange={(event) =>
                setSettingsDraft({ name: settingsName, description: event.target.value })
              }
            />
          </div>
          <div className="frow">
            <span />
            <div>
              <ConsoleButton
                variant="primary"
                disabled={
                  !settingsDraft || !settingsName.trim() || saveSettingsMutation.isPending
                }
                onClick={() => saveSettingsMutation.mutate(undefined)}
              >
                {t('console.common.save')}
              </ConsoleButton>
            </div>
          </div>
          {/* Trigger, concurrency, retry and policy bundle are not columns on
              the workflow record; they are shown as metadata_json carries
              them, and nothing on this page edits them. */}
          {(
            [
              ['trigger', t('console.wfDetail.fields.trigger'), paramString(workflow?.metadata_json || {}, 'trigger')],
              ['concurrency', t('console.wfDetail.fields.concurrency'), paramString(workflow?.metadata_json || {}, 'concurrency')],
              ['retry', t('console.wfDetail.fields.retry'), paramString(workflow?.metadata_json || {}, 'retry')],
              ['bundle', t('console.wfDetail.fields.bundle'), policyBundle === '—' ? '' : policyBundle],
            ] as const
          ).map(([key, label, value]) => (
            <div className="frow" key={key}>
              <label>
                {label}
                <small>{t('console.wfDetail.metadataHint')}</small>
              </label>
              <div className="mono">{value || '—'}</div>
            </div>
          ))}
          <div className="frow">
            <label style={{ color: 'var(--danger-foreground)' }}>
              {t('console.wfDetail.fields.archive')}
              <small>{t('console.wfDetail.fields.archiveHint')}</small>
            </label>
            <div>
              <ConsoleButton
                style={{ color: 'var(--danger-foreground)' }}
                disabled={!workflowId}
                onClick={() => setArchiveOpen(true)}
              >
                {t('console.wfDetail.fields.archiveBtn')}
              </ConsoleButton>
            </div>
          </div>
        </WorkbenchPanel>
      )}

      <ConsoleModal
        open={confirming != null}
        onOpenChange={(open) => !open && setConfirming(null)}
        title={t(
          confirming?.action === 'cancel'
            ? 'console.wfDetail.runControls.cancelTitle'
            : confirming?.action === 'retry'
              ? 'console.wfDetail.runControls.retryTitle'
              : confirming?.action === 'fail'
                ? 'console.wfDetail.runControls.failTitle'
                : 'console.wfDetail.runControls.replayTitle',
        )}
        confirmLabel={t(
          confirming?.action === 'cancel'
            ? 'console.wfDetail.runControls.cancel'
            : confirming?.action === 'retry'
              ? 'console.wfDetail.runControls.retry'
              : confirming?.action === 'fail'
                ? 'console.wfDetail.runControls.fail'
                : 'console.wfDetail.runControls.replay',
        )}
        destructive={confirming?.action === 'cancel' || confirming?.action === 'fail'}
        busy={confirmMutation.isPending}
        onConfirm={() => confirming && confirmMutation.mutate(confirming.runId)}
      >
        <div style={{ padding: '12px 16px', fontSize: 12.5, lineHeight: 1.6 }} className="dim">
          {t(
            confirming?.action === 'cancel'
              ? 'console.wfDetail.runControls.cancelConfirm'
              : confirming?.action === 'retry'
                ? 'console.wfDetail.runControls.retryConfirm'
                : confirming?.action === 'fail'
                  ? 'console.wfDetail.runControls.failConfirm'
                  : 'console.wfDetail.runControls.replayConfirm',
            { id: confirming?.runId ?? '' },
          )}
        </div>
      </ConsoleModal>

      <ConsoleModal
        open={publishOpen}
        onOpenChange={setPublishOpen}
        title={t('console.workflows.publishTitleModal')}
        note={t('console.workflows.publishModalNote')}
        confirmLabel={t('console.workflows.publishAction')}
        busy={publishMutation.isPending}
        onConfirm={() => publishMutation.mutate(undefined)}
      >
        <div style={{ padding: '12px 16px', fontSize: 12.5, lineHeight: 1.6 }} className="dim">
          {t('console.workflows.publishConfirm', { name })}
        </div>
      </ConsoleModal>

      <ConsoleModal
        open={archiveOpen}
        onOpenChange={setArchiveOpen}
        title={t('console.workflows.archiveTitle')}
        confirmLabel={t('console.workflows.archiveAction')}
        destructive
        busy={archiveMutation.isPending}
        onConfirm={() => archiveMutation.mutate(undefined)}
      >
        <div style={{ padding: '12px 16px', fontSize: 12.5, lineHeight: 1.6 }} className="dim">
          {t('console.workflows.archiveConfirm', { name })}
        </div>
      </ConsoleModal>
    </>
  )
}

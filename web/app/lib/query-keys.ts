/**
 * Every React Query key the app uses, by family.
 *
 * A key is an array whose first entries name what it caches: console pages
 * use `['console', area, ...]`, and a family is invalidated by its prefix
 * (`queryKeys.console('counts')` refreshes every navigation count). Building
 * keys here keeps the families closed: an area that is not listed does not
 * type-check, so a new page cannot cache under a name a refresh would miss.
 */

export const CONSOLE_AREAS = [
  'access',
  'agent',
  'agents',
  'approvals',
  'audit',
  'budgets',
  'chat',
  'costs',
  'counts',
  'dead-letters',
  'evaluations',
  'gateway',
  'knowledge',
  'models',
  'notifications',
  'overview',
  'panel',
  'plugins',
  'policies',
  'run-detail',
  'runs',
  'schedules',
  'secrets',
  'settings',
  'shell',
  'subject-names',
  'task-detail',
  'tasks',
  'trace-detail',
  'traces',
  'workflow',
  'workflows',
] as const

export type ConsoleArea = (typeof CONSOLE_AREAS)[number]

export const queryKeys = {
  /** A console page's data, under its area. */
  console: <const T extends readonly unknown[]>(area: ConsoleArea, ...parts: T) =>
    ['console', area, ...parts] as const,
  /** What the sign-in pages read before anyone is signed in. */
  auth: <const T extends readonly unknown[]>(...parts: T) => ['auth', ...parts] as const,
  /** Pickers inside the workflow builder's node editors. */
  workflowBuilder: <const T extends readonly unknown[]>(...parts: T) => ['workflow', ...parts] as const,
  /** A chat thread's message history. */
  chatMessages: <const T extends readonly unknown[]>(...parts: T) => ['chat-messages', ...parts] as const,
}

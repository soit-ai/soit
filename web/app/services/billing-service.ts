import { del, get, patch, post, type RequestConfigWithToast } from '@/utils/request'

export type BudgetScope = 'workspace' | 'api_key' | 'user' | 'agent' | 'session'
export type BudgetPeriod = 'day' | 'month'

/** Mirrors `BudgetResponse`. Amounts are decimal strings in `currency`. */
export interface Budget {
  id: string
  name: string
  scope_kind: BudgetScope | string
  /** Null for a workspace budget; the key, user, principal or agent otherwise. */
  scope_id?: string | null
  period: BudgetPeriod | string
  amount: string
  currency: string
  /** Percentages that notify workspace admins once per period when crossed. */
  thresholds: number[]
  /** A hard stop refuses model and tool calls once the budget is spent. */
  hard_stop: boolean
  status: 'active' | 'disabled' | string
  created_by: string
  created_at: string
  updated_at: string
}

/** Mirrors `BudgetStatusResponse`: where a budget stands in its current period. */
export interface BudgetStatus {
  budget: Budget
  period_start: string
  resets_at: string
  spent: string
  remaining: string
  percent: string
  /** Spend projected to the end of the period at the rate so far. */
  forecast: string
}

export interface BudgetCreate {
  name: string
  scope_kind: BudgetScope
  scope_id?: string
  period: BudgetPeriod
  amount: string
  currency: string
  thresholds: number[]
  hard_stop: boolean
}

export const listBudgetStatuses = (config?: RequestConfigWithToast): Promise<BudgetStatus[]> => {
  return get<BudgetStatus[]>('/billing/budgets/statuses', undefined, config)
}

export const createBudget = (
  data: BudgetCreate,
  config?: RequestConfigWithToast,
): Promise<Budget> => {
  return post<Budget>('/billing/budgets', data, config)
}

/** Scope, period and currency are fixed once a budget exists. */
export const updateBudget = (
  budgetId: string,
  data: {
    name?: string
    amount?: string
    thresholds?: number[]
    hard_stop?: boolean
    status?: 'active' | 'disabled'
  },
  config?: RequestConfigWithToast,
): Promise<Budget> => {
  return patch<Budget>(`/billing/budgets/${budgetId}`, data, config)
}

export const deleteBudget = (budgetId: string, config?: RequestConfigWithToast): Promise<void> => {
  return del(`/billing/budgets/${budgetId}`, undefined, config)
}

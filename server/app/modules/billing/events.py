"""Billing domain event types."""

BUDGET_THRESHOLD_REACHED = "billing.budget.threshold_reached"
"""Published when a cost carries a budget's spend across one of its thresholds.

Payload: budget_id, budget_name, scope_kind, scope_id, period, period_start,
threshold (percent), percent, spent, amount, currency, hard_stop. One event per
budget, period and threshold: the event id is derived from the three.
"""

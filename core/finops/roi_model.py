"""Parameterised ROI / unit-economics calculator.

ALL DEFAULTS ARE ILLUSTRATIVE ASSUMPTIONS for discussion, not forecasts or benchmarks.
Replace every number with your own measured data before using it in a business case.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class DoctorBotSaaSAssumptions(BaseModel):
    paying_clinicians: int = 5_000
    price_per_clinician_month_usd: float = 49.0
    queries_per_clinician_month: int = 120
    inference_cost_per_query_usd: float = 0.004
    infra_cost_per_query_usd: float = 0.0015
    escalation_rate: float = 0.03
    pharmacist_cost_per_review_usd: float = 2.0
    graph_hosting_monthly_usd: float = 4_500.0
    content_licensing_monthly_usd: float = 12_000.0
    support_monthly_usd: float = 6_000.0


class RegulatoryProductivityAssumptions(BaseModel):
    submissions_per_year: int = 40
    manual_hours_per_submission: float = 120.0
    automatable_fraction: float = 0.35
    loaded_hourly_rate_usd: float = 95.0
    rework_cycles_avoided_per_year: float = 12.0
    cost_per_rework_cycle_usd: float = 8_000.0
    platform_annual_cost_usd: float = 180_000.0


class B2BSourcingAssumptions(BaseModel):
    rfqs_per_year: int = 12_000
    manual_minutes_per_rfq: float = 45.0
    automated_minutes_per_rfq: float = 8.0
    auto_execute_rate: float = 0.70
    analyst_hourly_rate_usd: float = 60.0
    compliance_error_rate_before: float = 0.03
    compliance_error_rate_after: float = 0.005
    cost_per_compliance_error_usd: float = 2_500.0
    platform_annual_cost_usd: float = 250_000.0


def _payback_months(investment: float, annual_benefit: float) -> float | None:
    return round(12 * investment / annual_benefit, 1) if annual_benefit > 0 else None


def doctorbot_saas(a: DoctorBotSaaSAssumptions | None = None) -> dict[str, Any]:
    a = a or DoctorBotSaaSAssumptions()
    monthly_rev = a.paying_clinicians * a.price_per_clinician_month_usd
    queries = a.paying_clinicians * a.queries_per_clinician_month
    variable = queries * (a.inference_cost_per_query_usd + a.infra_cost_per_query_usd)
    review = queries * a.escalation_rate * a.pharmacist_cost_per_review_usd
    fixed = a.graph_hosting_monthly_usd + a.content_licensing_monthly_usd + a.support_monthly_usd
    cogs = variable + review + fixed
    gp = monthly_rev - cogs
    per_clin_var = a.queries_per_clinician_month * (a.inference_cost_per_query_usd + a.infra_cost_per_query_usd) \
        + a.queries_per_clinician_month * a.escalation_rate * a.pharmacist_cost_per_review_usd
    contrib = a.price_per_clinician_month_usd - per_clin_var
    return {
        "scenario": "DoctorBot SaaS (illustrative)",
        "monthly_revenue_usd": round(monthly_rev, 2),
        "monthly_queries": queries,
        "monthly_inference_and_infra_usd": round(variable, 2),
        "monthly_pharmacist_review_usd": round(review, 2),
        "monthly_fixed_usd": round(fixed, 2),
        "monthly_cogs_usd": round(cogs, 2),
        "monthly_gross_profit_usd": round(gp, 2),
        "gross_margin_pct": round(100 * gp / monthly_rev, 2) if monthly_rev else None,
        "cost_per_query_usd": round(cogs / queries, 4) if queries else None,
        "breakeven_clinicians": int(fixed / contrib) + 1 if contrib > 0 else None,
    }


def regulatory_productivity(a: RegulatoryProductivityAssumptions | None = None) -> dict[str, Any]:
    a = a or RegulatoryProductivityAssumptions()
    hours_saved = a.submissions_per_year * a.manual_hours_per_submission * a.automatable_fraction
    labor = hours_saved * a.loaded_hourly_rate_usd
    rework = a.rework_cycles_avoided_per_year * a.cost_per_rework_cycle_usd
    benefit = labor + rework
    net = benefit - a.platform_annual_cost_usd
    return {
        "scenario": "Regulatory / CRO dossier productivity (illustrative)",
        "annual_hours_saved": round(hours_saved, 1),
        "annual_labor_savings_usd": round(labor, 2),
        "annual_rework_avoidance_usd": round(rework, 2),
        "annual_gross_benefit_usd": round(benefit, 2),
        "annual_platform_cost_usd": a.platform_annual_cost_usd,
        "annual_net_benefit_usd": round(net, 2),
        "roi_pct": round(100 * net / a.platform_annual_cost_usd, 1) if a.platform_annual_cost_usd else None,
        "payback_months": _payback_months(a.platform_annual_cost_usd, benefit),
    }


def b2b_sourcing(a: B2BSourcingAssumptions | None = None) -> dict[str, Any]:
    a = a or B2BSourcingAssumptions()
    auto = a.rfqs_per_year * a.auto_execute_rate
    minutes_saved = auto * (a.manual_minutes_per_rfq - a.automated_minutes_per_rfq)
    labor = minutes_saved / 60 * a.analyst_hourly_rate_usd
    errors_avoided = a.rfqs_per_year * (a.compliance_error_rate_before - a.compliance_error_rate_after)
    err_value = errors_avoided * a.cost_per_compliance_error_usd
    benefit = labor + err_value
    net = benefit - a.platform_annual_cost_usd
    return {
        "scenario": "B2B healthcare sourcing (illustrative)",
        "auto_executed_rfqs": int(auto),
        "annual_hours_saved": round(minutes_saved / 60, 1),
        "annual_labor_savings_usd": round(labor, 2),
        "compliance_errors_avoided": round(errors_avoided, 1),
        "annual_error_avoidance_usd": round(err_value, 2),
        "annual_gross_benefit_usd": round(benefit, 2),
        "annual_platform_cost_usd": a.platform_annual_cost_usd,
        "annual_net_benefit_usd": round(net, 2),
        "roi_pct": round(100 * net / a.platform_annual_cost_usd, 1) if a.platform_annual_cost_usd else None,
        "payback_months": _payback_months(a.platform_annual_cost_usd, benefit),
    }


def run_all_illustrative() -> dict[str, Any]:
    return {
        "disclaimer": "Illustrative model assumptions only - replace with measured data.",
        "doctorbot_saas": doctorbot_saas(),
        "regulatory_productivity": regulatory_productivity(),
        "b2b_sourcing": b2b_sourcing(),
    }

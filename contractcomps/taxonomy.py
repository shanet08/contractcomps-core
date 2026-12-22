"""Clause taxonomy for community college contracts (first sector).

Each clause type says what to look for, what fields to extract, and which
keywords find candidate pages. Add sectors by adding new lists, not new code.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ClauseType:
    key: str
    label: str
    keywords: tuple          # lowercase phrases that mark candidate pages
    fields: tuple            # fields the extractor must return
    units: tuple = ("classified", "faculty", "academic_professional")
    choices: tuple = ()      # (field, (allowed values...)) pairs for fields with a fixed list


# Lump-sum rule ("capture all, tag each type"): every lump-sum or one-time-type cash
# payment not added to base pay is kept and labelled with one of these types.
PAYMENT_TYPES = ("ratification_signing", "across_the_board_one_time", "retroactive",
                 "top_step_or_red_circle", "longevity_milestone", "in_lieu_of_step", "stipend", "other")

# Where a health plan is bought; contracts often point to OEBB or a plan document instead of stating premiums.
PLAN_SOURCES = ("oebb", "college_plan", "trust_or_union_plan", "not_stated")

# One plain-English sentence per type, shown next to the type in reports and display screens.
PAYMENT_TYPE_NOTES = {
    "ratification_signing": "Paid once for ratifying or signing the agreement; not added to base pay.",
    "across_the_board_one_time": "A one-time payment to everyone in the group; not added to base pay, so it does not compound.",
    "retroactive": "Back pay for a period before the contract was signed; not new money going forward.",
    "top_step_or_red_circle": "Paid to employees at the top step or above their range (red-circled) instead of a raise to base pay.",
    "longevity_milestone": "Paid for reaching a service milestone; may recur, and only employees who reach the milestone get it.",
    "in_lieu_of_step": "Paid instead of a step increase; not added to base pay.",
    "stipend": "Paid for an extra duty, role or credential; may recur, and only employees doing that work get it.",
    "other": "A lump-sum payment that fits none of the other types; read the quote for details.",
}


COMMUNITY_COLLEGE = [
    ClauseType("wage_increase", "Wage increase (COLA / across-the-board)",
               ("cost of living", "cola", "pay table will be adjusted", "salary schedule", "wage increase", "structural adjustment", "wages", "increased by", "inflation", "cpi", "consumer price index", "market comparability", "% to step"),
               ("effective_date", "amount", "amount_type", "applies_to", "conditions")),
    ClauseType("step_schedule", "Step increases",
               ("step increase", "step advancement", "one step", "advance one step", "top step",
                "next step", "step movement", "step placement"),
               ("effective_date", "steps_per_year", "approx_pct_per_step", "top_step_rule", "eligibility")),
    ClauseType("longevity", "Longevity pay",
               ("longevity",), ("threshold_years", "amount", "amount_type", "frequency")),
    ClauseType("one_time_payment", "One-time payments / bonuses",
               ("ratification bonus", "one-time payment", "one-time bonus", "one-time merit bonus", "signing bonus", "retention bonus", "lump sum", "stipend",
                "retroactive", "red-circle", "red circled", "lump-sum", "longevity", "in lieu"),
               ("amount", "trigger", "payable_by", "payment_type"),
               choices=(("payment_type", PAYMENT_TYPES),)),
    ClauseType("reopener", "Wage or economic reopener",
               ("reopen", "re-open", "renegotiat", "open this agreement", "midterm negotiations", "243.698", "243.702"),
               ("trigger", "timing", "deadline", "scope", "additional_articles")),
    ClauseType("retroactivity", "Retroactive pay if contract expires",
               ("retroactiv",), ("applies_to", "conditions")),
    ClauseType("health_insurance", "Health insurance employer contribution",
               ("premium", "health insurance", "medical plan", "employer contribution", "oebb", "insurance benefits",
                "medical, dental", "cafeteria plan", "opt out", "opt-out"),
               ("plan_source", "employer_share_pct", "monthly_cap", "tier", "employee_share", "opt_out_amount", "cost_sharing_rule"),
               choices=(("plan_source", PLAN_SOURCES),)),
    ClauseType("retirement", "Retirement / PERS pickup",
               ("pers", "retirement", "employer pick up", "pick-up", "pickup", "6%", "403(b)", "457"),
               ("pers_pickup_pct", "who_pays", "match_pct", "conditions")),
    ClauseType("sick_leave", "Sick leave",
               ("sick leave",), ("hours_per_year", "days_per_year", "accrual_cap", "conditions")),
    ClauseType("vacation", "Vacation / annual leave",
               ("vacation", "annual leave", "paid time off", "pto"),
               ("accrual_by_years_of_service", "accrual_cap", "conditions"), ("classified", "academic_professional")),
    ClauseType("holidays", "Paid holidays and personal days",
               ("holiday", "personal leave", "personal day", "floating holiday"),
               ("holiday_count", "personal_days", "holidays_named")),
    ClauseType("layoff_bumping", "Layoff, recall and bumping",
               ("layoff", "reduction in force", "bumping", "recall", "retrenchment"),
               ("order_basis", "notice_days", "bumping", "recall_months"),
               choices=(("order_basis", ("seniority", "seniority_with_qualifications", "other")), ("bumping", ("yes", "no")))),
    ClauseType("contracting_out", "Contracting out / subcontracting",
               ("contracting out", "subcontract", "outsourc"), ("restriction", "notice_days", "bargaining_required")),
    ClauseType("workload", "Workload and overload (faculty)",
               ("workload", "overload", "load credits"), ("full_load", "overload_rate"), ("faculty",)),
    ClauseType("grievance", "Grievance and arbitration",
               ("grievance", "arbitration"),
               ("definition", "step_count", "filing_days", "binding_arbitration", "arbitrator_cost"),
               choices=(("definition", ("contract_only", "contract_and_policy_or_practice", "other")),
                        ("binding_arbitration", ("yes", "no")))),
    ClauseType("evaluation", "Performance evaluation",
               ("evaluation", "evaluated", "performance review", "appraisal", "observation"),
               ("cycle_years", "evaluator", "student_evaluations", "grievable"),
               choices=(("student_evaluations", ("yes", "no")), ("grievable", ("yes", "no", "procedure_only")))),
    ClauseType("management_rights", "Management rights",
               ("management rights", "rights of the college", "rights of management"), ("scope", "limits")),
    ClauseType("term", "Term and successor language",
               ("term of agreement", "duration", "expire", "successor agreement"), ("start", "end", "evergreen")),
]

BY_KEY = {c.key: c for c in COMMUNITY_COLLEGE}

"""Rule-based risk flags for proposal language, by perspective.
Starting point only: flags are prompts for review by a labor professional or
counsel, not legal advice. Each rule carries why it matters and a sample
alternative the user can edit. An LLM layer can add rules; rules stay auditable."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    key: str
    pattern: str
    side: str          # who is exposed: "union", "management" or "both"
    severity: str      # high / medium / low
    why: str
    alternative: str


RULES = [
    Rule("sole_discretion", r"sole (and absolute )?discretion", "union", "high",
         "Removes review of the decision, including through the grievance procedure.",
         "...in its discretion, exercised reasonably and consistently with this Agreement."),
    Rule("waiver", r"\b(waive[sd]?|waiver)\b", "union", "high",
         "A waiver of statutory or contractual rights is hard to undo.",
         "Delete, or limit to the specific right and the specific period."),
    Rule("contracting_out_unrestricted", r"(contract(ing)? out|subcontract\w*)[^.]{0,80}(without|no) (notice|bargain)", "union", "high",
         "Allows unit work to leave the unit without notice or bargaining.",
         "The College shall give [60] days' notice and, on request, bargain the effects before contracting out unit work."),
    Rule("at_will", r"\bat[- ]will\b", "union", "medium",
         "May conflict with just-cause discipline protections.",
         "Employees who have completed probation may be disciplined only for just cause."),
    Rule("open_ended_reopener", r"reopen[^.]{0,120}(any|all) (article|provision|term)", "management", "high",
         "Lets either side reopen the whole agreement mid-term, creating cost uncertainty.",
         "Limit reopening to the named article(s) and a defined trigger and deadline."),
    Rule("automatic_cola_cpi", r"(cpi|consumer price index)[^.]{0,120}(adjust|increase|cola)", "management", "medium",
         "Index-linked pay makes cost depend on inflation outside the college's control.",
         "Cap the adjustment at [3.0]% and state which index, region and month apply."),
    Rule("retro_pay_uncapped", r"retroactiv\w+[^.]{0,100}(all|full)", "management", "medium",
         "Uncapped retroactive pay creates a liability that grows during a long bargain.",
         "Retroactive to [date] for employees on payroll at ratification only."),
    Rule("no_layoff", r"(no|shall not)[^.]{0,40}(layoff|lay off|reduction in force)", "management", "high",
         "A layoff ban removes the main budget tool in a funding shortfall (relevant to HB 4124-style reviews).",
         "Layoff only after [90] days' notice, by seniority within classification, after other measures are considered."),
    Rule("evergreen", r"(automatically|shall) (renew|continue)[^.]{0,80}(until|unless)", "both", "medium",
         "Auto-renewal can lock terms past the intended end date.",
         "State a fixed end date and that terms continue only during bargaining of a successor."),
    # More rules for employer-side exposure are to be written from public sources (PECBA, ERB orders and
    # awards, comparator contract language), each with its citation.
]


def scan(text, side="both"):
    """Return list of findings with the exact sentence they appear in."""
    findings = []
    sentences = re.split(r"(?<=[.;])\s+", text)
    for rule in RULES:
        if side != "both" and rule.side not in (side, "both"):
            continue
        for s in sentences:
            if re.search(rule.pattern, s, flags=re.I):
                findings.append({"rule": rule.key, "severity": rule.severity, "sentence": s.strip(),
                                 "why": rule.why, "suggested_alternative": rule.alternative})
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(findings, key=lambda f: order[f["severity"]])

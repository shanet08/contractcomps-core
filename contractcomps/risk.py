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
    basis: str = ""    # the public source the rule rests on (statute section, or comparator evidence in the corpus)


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
    # Employer-side rules written Dec 12 2026 from public sources only: Oregon PECBA (ORS 243.650-243.809) and the
    # comparator contracts in this corpus. Each cites its basis. "No limit" rules look within one sentence only.
    Rule("midterm_change_consent", r"(shall not|may not|will not)[^.]{0,60}(change|modify|alter|implement)[^.]{0,120}"
         r"without[^.]{0,30}(agreement|consent|approval)[^.]{0,20}(association|union|federation)", "management", "high",
         "Requires the union's agreement for changes during the term, which gives up the employer's right to implement "
         "after the 90-day expedited bargaining period.",
         "The Employer will give notice and bargain changes to mandatory subjects as required by ORS 243.698.",
         "ORS 243.698(4): expedited bargaining ends 90 calendar days after the employer's written notice is sent, "
         "and the employer may then implement without further obligation to bargain."),
    Rule("maintain_all_conditions", r"(past practices?|existing (benefits|conditions|practices)|working conditions)"
         r"[^.]{0,60}(shall|will) (continue|be maintained|remain)|(maintain|continue)[^.]{0,40}(all|any) (past practices?|"
         r"existing (benefits|conditions|practices))", "management", "high",
         "Turns every unwritten practice into a contract term that only mutual agreement can change.",
         "This Agreement is the complete agreement of the parties; practices not stated here are not binding.",
         "ORS 243.650(7)(a): 'employment relations' includes 'other conditions of employment'. Our reading, not "
         "statute text: written terms bind until changed by agreement, so an open-ended clause binds conditions "
         "nobody listed."),
    Rule("permissive_subject", r"(minimum staffing|staffing levels?|criteria for (the )?evaluation|evaluation criteria|"
         r"assignment of duties|scheduling of (services|classes)|school calendar|curriculum)", "management", "medium",
         "May be a permissive subject: the employer need not bargain it, and agreeing to it puts a management right into "
         "the contract.",
         "Leave it out, or state it as the Employer's right after consultation with the Association.",
         "ORS 243.650(7)(e)(B) (school districts) and (7)(g) (most other employers) exclude these subjects from "
         "'employment relations'; (7)(f) covers police, fire and corrections. Exceptions: (7)(g) keeps staffing and "
         "safety with a direct and substantial effect on employee safety, and workload whose effect is not "
         "insubstantial; (7)(e)(A) makes class size and caseload limits in Title I schools mandatory."),
    Rule("internal_parity", r"\bme[- ]too\b|\bparity\b|most[- ]favou?red|same (percentage )?(increase|raise|adjustment)"
         r"[^.]{0,60}(any )?other (unit|bargaining unit|group|employees)", "management", "high",
         "Ties this unit's pay to whatever any other unit later wins, so one settlement re-prices several.",
         "Delete; compare pay with the same work at comparable employers instead.",
         "ORS 243.746(4)(e): interest arbitrators compare overall compensation with employees performing similar "
         "services in comparable communities (same or nearest population range within Oregon). Internal parity is "
         "not a listed factor; it could come in only under (4)(h), and only if (a) to (g) are not enough."),
    Rule("grievance_beyond_contract", r"grievance[^.]{0,80}\bany (dispute|complaint|claim|matter|concern)", "management", "medium",
         "Sends disputes outside the contract (policy, discretion, past practice) to grievance and arbitration.",
         "A grievance is a claim that the Employer violated or misapplied a specific provision of this Agreement.",
         "Comparator contracts: most define a grievance by the agreement's terms (interpretation, application or "
         "violation); see the Grievance comparison."),
    Rule("uncapped_load", r"^(?!.*(not (to )?exceed|no more than|maximum|up to|\bcap)).*\boverloads?\b[^.]{0,80}"
         r"(shall|will|may) (be )?(assign|accept|offer|paid)", "management", "medium",
         "Overload has no stated limit, so cost and workload can grow without a ceiling.",
         "Overload shall not exceed [X] load units per term without the [Dean's] approval.",
         "Comparator contracts: most faculty contracts in the corpus cap overload; see the Workload comparison (load caps)."),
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
                                 "why": rule.why, "suggested_alternative": rule.alternative,
                                 "basis": rule.basis})
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(findings, key=lambda f: order[f["severity"]])

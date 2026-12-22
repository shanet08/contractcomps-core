"""Roster-first personnel costing (benefits slice 2).

One engine, two uses:
- a de-identified roster (one row per employee) costed under a unit's contract terms and the
  employer's rates: the scenario module (slice 3: rosters are the employer's private data and are never saved here);
- a one-row roster, the "reference employee" (median step, family health tier), costed per college
  for the peer total-compensation card.

Every input is labelled: a roster value, an entered rate, or a contract term. Nothing is guessed: a
cost line whose input is missing is listed in `missing`, not filled with a default.

Rates are entered as a share of pay (`pct`, e.g. 0.0145) or dollars per FTE per year (`per_fte`).
Contract terms per unit:
    health_monthly   {tier: employer $ per month}  (or health_pct + premium_monthly {tier: $})
    opt_out_monthly  $ per month paid to an employee who waives coverage
    pers_pickup_pct  share of pay the college pays as the employee's 6% PERS contribution
Rates (employer, same for every unit unless given per unit):
    pers_employer    {pers tier: share of pay}, e.g. {"tier1_2": 0.25, "opsrp": 0.20}
    lines            {name: {"pct": share} or {"per_fte": $} [, "cap": wage base]}  e.g. medicare,
                     social_security (cap = wage base), unemployment, workers_comp, any custom line
"""

TIERS = ("employee", "employee_spouse", "employee_children", "family")


def health_cost(tier, terms):
    """Employer health $ per year for one tier, or None when the contract terms don't give it."""
    if tier in (None, "", "waive"):
        return 0.0
    monthly = (terms.get("health_monthly") or {}).get(tier)
    if monthly is None and terms.get("health_pct") is not None:
        premium = (terms.get("premium_monthly") or {}).get(tier)
        monthly = None if premium is None else premium * terms["health_pct"]
    return None if monthly is None else round(monthly * 12, 2)


def plan_cost(plan, tier, terms):
    """Employer $ per year for a plan and tier from terms["premiums"] {(plan, tier): employer $ per month},
    capped by terms["health_cap"] {tier: $ per month} when a scenario sets one. None when not on the sheet."""
    monthly = (terms.get("premiums") or {}).get((plan, tier))
    if monthly is None:
        return None
    cap = (terms.get("health_cap") or {}).get(tier)
    return round(12 * (monthly if cap is None else min(monthly, cap)), 2)


def cost_employee(e, terms, rates):
    """{line: $ per year} for one roster row, plus 'missing': [lines that could not be costed]."""
    fte = float(e.get("fte", 1) or 0)
    pay = float(e["salary"])          # annual salary actually paid (already FTE-adjusted)
    out, missing = {"salary": round(pay, 2)}, []
    for k in ("extra_pay", "lump_sum"):      # recurring stipends/differentials; one-time payments
        if e.get(k):
            out[k] = round(float(e[k]), 2)
    pers_pay = pay + out.get("extra_pay", 0) + (out.get("lump_sum", 0) if e.get("lump_pers", True) else 0)
    pay += out.get("extra_pay", 0) + out.get("lump_sum", 0)

    pickup = terms.get("pers_pickup_pct")
    if e.get("pers_tier") not in (None, "", "none"):
        if pickup is None:
            missing.append("pers_pickup")
        else:
            out["pers_pickup"] = round(pers_pay * pickup, 2)
        er = (rates.get("pers_employer") or {}).get(e["pers_tier"])
        if er is None:
            missing.append("pers_employer")
        else:
            out["pers_employer"] = round(pers_pay * er, 2)

    tier = e.get("health_tier")
    if e.get("plan") and tier not in (None, "", "waive"):
        h = plan_cost(e["plan"], tier, terms)
        if h is None:
            missing.append("health")
        else:
            out["health"] = round(h * min(fte, 1) if terms.get("health_prorated") else h, 2)
    elif tier == "waive":
        if terms.get("opt_out_monthly") is None:
            missing.append("opt_out")
        else:
            out["opt_out"] = round(12 * terms["opt_out_monthly"] * min(fte, 1), 2)
    else:
        h = health_cost(tier, terms)
        if h is None:
            missing.append("health")
        else:
            out["health"] = round(h * min(fte, 1) if terms.get("health_prorated") else h, 2)

    for name, r in (rates.get("lines") or {}).items():
        if "per_fte" in r:
            out[name] = round(r["per_fte"] * fte, 2)
        else:
            base = min(pay, r["cap"]) if r.get("cap") else pay
            out[name] = round(base * r["pct"], 2)

    out["total"] = round(sum(v for k, v in out.items()), 2)
    out["benefits"] = round(out["total"] - out["salary"] - out.get("extra_pay", 0) - out.get("lump_sum", 0), 2)
    out["missing"] = missing
    return out


def cost_roster(roster, terms_by_unit, rates):
    """Totals by cost line, overall and by unit. Row-level results are not returned, so the output
    carries no employee data."""
    total, by_unit, missing = {}, {}, {}
    for e in roster:
        c = cost_employee(e, terms_by_unit[e["unit"]], rates)
        u = by_unit.setdefault(e["unit"], {"employees": 0, "fte": 0.0})
        u["employees"] += 1
        u["fte"] += float(e.get("fte", 1) or 0)
        for k, v in c.items():
            if k == "missing":
                for m in v:
                    missing[m] = missing.get(m, 0) + 1
                continue
            total[k] = round(total.get(k, 0) + v, 2)
            u[k] = round(u.get(k, 0) + v, 2)
    return {"total": total, "by_unit": by_unit, "missing": missing}


def what_if(roster, cola_pct=0.0):
    """The same roster with every salary raised by cola_pct (e.g. 0.03). More levers come with slice 3."""
    return [dict(e, salary=round(float(e["salary"]) * (1 + cola_pct), 2)) for e in roster]


def compare(base, alt):
    """Line-by-line change from a baseline cost_roster() result to an alternative."""
    keys = sorted(set(base["total"]) | set(alt["total"]))
    return {k: round(alt["total"].get(k, 0) - base["total"].get(k, 0), 2) for k in keys}


# ---------- multi-year projection from an employee census (slice 3) ----------

def _blend(before, after, month):
    """Annual value when `after` starts in calendar month `month` of a July-June fiscal year."""
    share = (12 - (month - 7) % 12) / 12      # July = whole year, January = half
    return before * (1 - share) + after * share


def _in(x, r):
    """groups lists (unit, group) pairs or bare group names (every unit)."""
    return not x.get("groups") or (r["unit"], r["group"]) in x["groups"] or r["group"] in x["groups"]


def _year(rows, states, groups, y, lev, with_lumps):
    """({total, groups}, next states) for fiscal year y. lev = scenario levers, or None for the baseline."""
    tot, by, cls, nxt = {}, {}, {}, []
    for r, (step0, r0) in zip(rows, states):
        nxt.append((step0, r0))
        if r.get("status") == "leave_without_pay":
            continue
        g = groups[(r["unit"], r["group"])]
        sched, top = g["schedule"], g["top"]
        for x in (lev["new_top"] if lev else ()):
            if x["year"] <= y and _in(x, r) and (r["level"], top) in sched:
                sched = dict(sched)
                sched[(r["level"], top + g["steps_per_year"])] = sched[(r["level"], top)] * (1 + x["pct"] / 100)
                top += g["steps_per_year"]
        on = not r.get("off_schedule") and (r["level"], step0) in sched
        step1 = step0
        if on and step0 < top and not (lev and y in lev["freeze"]) and (y > 1 or r.get("step_in_year1")):
            step1 = min(step0 + g["steps_per_year"], top)
            step1 = step1 if (r["level"], step1) in sched else step0
        ratio = lambda k: sched[(r["level"], k)] / sched[(r["level"], r["payroll_step"])] if on else 1.0
        step_factor = _blend(ratio(step0), ratio(step1), r.get("step_month") or 7)
        # shortcut: a step and a raise landing in different mid-year months are blended separately (small cross term)
        raise_factor, r1 = r0, r0
        for x in (lev["raises"] if lev else ()):
            if x["year"] == y and _in(x, r):
                raise_factor = _blend(raise_factor, raise_factor * (1 + x["pct"] / 100), x.get("month") or 7)
                r1 *= 1 + x["pct"] / 100
        e = {"fte": r["fte"], "salary": r["salary"] * step_factor * raise_factor, "extra_pay": r.get("extra_pay", 0),
             "plan": r.get("plan"), "health_tier": r.get("health_tier"), "pers_tier": r.get("pers_tier")}
        fl = lev and lev.get("floor")
        if fl and y >= fl.get("year", 1) and _in(fl, r):
            e["salary"] = max(e["salary"], fl["amount"] * r["fte"])     # floor is $ per 1.0 FTE per year
        for x in (lev["lumps"] if lev and with_lumps else ()):
            if (x["year"] == y and _in(x, r) and r.get("status") != "vacant_budgeted" and r["fte"] >= x.get("min_fte", 0)
                    and (not x.get("top_only") or (on and step1 >= top))):
                e["lump_sum"] = e.get("lump_sum", 0) + x["amount"] * (min(r["fte"], 1) if x.get("prorate", True) else 1)
                e["lump_pers"] = x.get("pers", True)
        terms = g["terms"]
        if lev and lev.get("health_cap"):
            terms = dict(terms, health_cap=lev["health_cap"])
        if lev and lev.get("opt_out_monthly") is not None:
            terms = dict(terms, opt_out_monthly=lev["opt_out_monthly"])
        by_year = g["rates"].get("by_year") or {}
        rates = by_year[max(k for k in by_year if k <= y)] if any(k <= y for k in by_year) else g["rates"]
        added = {f"added: {x['name']}": x["line"] for x in (lev["other_costs"] if lev else ()) if x["year"] <= y and _in(x, r)}
        if added:
            rates = dict(rates, lines={**(rates.get("lines") or {}), **added})
        if "pers_pickup_pct" in rates:      # a pickup that changes in a later year
            terms = dict(terms, pers_pickup_pct=rates["pers_pickup_pct"])
        c = cost_employee(e, terms, rates)
        b = by.setdefault(f"{r['unit']} {r['group']}", {"employees": 0, "fte": 0.0, "missing": {}})
        b["employees"] += 1
        b["fte"] = round(b["fte"] + r["fte"], 3)
        for m in c.pop("missing"):
            b["missing"][m] = b["missing"].get(m, 0) + 1
        for k, v in c.items():
            tot[k] = round(tot.get(k, 0) + v, 2)
            b[k] = round(b.get(k, 0) + v, 2)
        k = cls.setdefault(f"{r['unit']} {r['group']} {r.get('classification') or '(no class)'}", {"employees": 0, "total": 0.0})
        k["employees"] += 1
        k["total"] = round(k["total"] + c.get("total", 0), 2)
        nxt[-1] = (step1, r1)
    return {"total": tot, "groups": by, "classes": cls}, nxt


def project(rows, groups, years=1, raises=(), lumps=(), freeze=(), health_cap=None, opt_out_monthly=None, new_top=(), floor=None,
            other_costs=()):
    """Cost a census year by year: baseline (steps as usual, current terms) and the scenario (the levers).

    rows: census rows from census.load(): unit, group, level, payroll_step, fte, salary (base pay), extra_pay,
          step_month (calendar month the next step lands, None = July), off_schedule, status, plan,
          health_tier, pers_tier.
    groups: {(unit, group): {"terms", "rates", "schedule": {(level, step): annual}, "steps_per_year", "top"}}
    raises: [{"year": 1.., "pct": 3.0, "month": 7, "groups": [(unit, group) or group] or None}], compounding
    lumps:  [{"year": 1.., "amount": 1500, "groups", "min_fte": 0, "top_only": False, "prorate": True, "pers": True}]
    freeze: scenario years with no step movement; health_cap {tier: $/month}; opt_out_monthly: $/month.
    new_top: [{"year", "pct", "groups"}] adds a step above the top, pct above the old top, from that year (people at the
             top reach it at their next step movement). floor: {"amount": $ per 1.0 FTE per year, "year", "groups"}.
    other_costs: [{"name", "line": {"pct": share} or {"per_fte": $ per year}, "year", "groups"}] new employer costs from that
             year on, e.g. paying the employees' share of Paid Leave Oregon.
    Year 1 is the census fiscal year: rows are already placed; only rows with step_in_year1 move that year.
    Returns per year: status quo total (no steps, no raise), baseline, scenario (incl. lump sums), ongoing change,
    one-time change, change by line.
    Totals only: nothing per employee."""
    lev = {"raises": raises, "lumps": lumps, "freeze": set(freeze), "health_cap": health_cap, "opt_out_monthly": opt_out_monthly,
           "new_top": new_top, "floor": floor, "other_costs": other_costs}
    start = [(r["payroll_step"], 1.0) for r in rows]
    still = {"raises": (), "lumps": (), "freeze": set(range(1, years + 1)), "health_cap": None, "opt_out_monthly": None,
             "new_top": (), "floor": None, "other_costs": ()}   # status quo: no step movement, no raise, current terms
    bs, ss, out = start, start, []
    for y in range(1, years + 1):
        frozen, _ = _year(rows, start, groups, y, still, False)
        base, bs_next = _year(rows, bs, groups, y, None, False)
        ongoing, ss_next = _year(rows, ss, groups, y, lev, False)
        scen, _ = _year(rows, ss, groups, y, lev, True)
        t = lambda x: x["total"].get("total", 0)
        out.append({"year": y, "status_quo": t(frozen), "baseline": base, "scenario": scen, "ongoing_change": round(t(ongoing) - t(base), 2),
                    "one_time": round(t(scen) - t(ongoing), 2), "change": compare(base, scen)})
        bs, ss = bs_next, ss_next
    return out

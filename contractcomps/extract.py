"""Extract one clause type from a contract, then verify it.
Rule: the model must return the exact quote and the PDF page. Nothing is
stored as verified unless verify() passes. Two independent runs must agree.
A contract can cover several employee groups (e.g. faculty and professional staff)
with different provisions for the same clause: each group gets its own record."""
import re

from .llm import parse_json
from .taxonomy import ClauseType, COMMUNITY_COLLEGE

CHOICE_FIELDS = {f for c in COMMUNITY_COLLEGE for f, _ in c.choices}
from .verify import verify, numbers, count_keyword, loose

SYSTEM = ("You extract clauses from union contracts. Return ONLY JSON: "
          '{"found": bool, "items": [{"group": "employee group as the contract names it, or all", '
          '"pdf_page": int, "quote": "exact sentence(s) copied verbatim", "fields": {...}}]}. '
          "Give one item per employee group that has its OWN provision for this clause. If one "
          'provision applies to the whole bargaining unit, return a single item with group "all". '
          "Do not split one provision into several items, and never put two groups' provisions in "
          "one item. Copy the quote exactly. Never infer values that are not in the quote. "
          "The quote MUST contain every number, percentage and dollar figure you report, "
          "so include the lines or table rows that hold them, not just an introductory sentence. "
          "If the figures are in a table, copy the table lines as they appear. "
          "In fields, put only values that appear in the quote; use null for anything else. "
          "In amount fields give only the amounts; put dates and years in the date field, "
          "written exactly as the quote writes them. "
          "Return found=true only if the quote is actually this kind of clause. "
          "For one-time payments: return every lump-sum or one-time-type cash payment that is not "
          "added to base pay, one item per distinct payment, each with payment_type set to one of the "
          "allowed values. If one group has more than one such payment, return each as its own item "
          'and name them "all", "all #2", and so on (or "faculty", "faculty #2" for one group). '
          "Recurring payments still count and are tagged by type (for example longevity or milestone "
          "bonuses, or stipends). Salary-schedule raises and step increases are not lump sums: "
          "found=false for those. "
          "A reopener is any provision letting a party reopen the agreement (or part of it) mid-term "
          "for economic terms, including wages, insurance or benefits. For a reopener: in trigger put what "
          "starts it; in timing put when it can be opened (for example 'by Feb 1 of year 2'); in scope "
          "put the economic articles named (for example 'Article 9 Compensation; Article 21 Insurance', "
          "or 'Article 14 Insurance only'); in additional_articles put any extra articles that can be "
          "opened and the rule for choosing them (for example 'each party may open up to 2 additional "
          "articles of its choice'), or null if there are none. A reopener quote must include every "
          "sentence that names the articles that can be opened or the additional-article rule (use ... "
          "only if you must leave text out between them). If the contract has more than one reopener "
          "(for example a scheduled wage reopener and a separate insurance-cost trigger), return each "
          "as its own item, with group all unless it covers only one group. Automatic-renewal clauses, notice of "
          "reopening at expiry, and non-economic reopeners (for example a grievance hearing being "
          "'reopened', or renegotiating a clause struck down by law under severability) are not "
          "reopeners: found=false. Check which employee group each provision covers and "
          "name that group in the item (for example faculty, professional or classified when the "
          "contract has separate provisions for them); the quote must be that group's own provision. "
          "Look for sentences that set a different rule for one group, such as 'For Professional "
          "employees, ...' or a separate table for part-time or adjunct staff, and return each as its "
          "own item, even when it sits in the same section as another group's provision. "
          "Benefits and contract topics (health insurance, retirement, sick leave, vacation, holidays, "
          "grievance, layoff, evaluation): give one item per group with its own rule. If the contract says "
          "the benefit is set elsewhere (OEBB, a plan document, board policy, a side letter), return that "
          "sentence as the quote, put the place in the matching field, and leave the amounts null. For "
          "vacation, copy the whole accrual table by years of service. For holidays, count only the paid "
          "holidays the quote lists in holiday_count. For grievance step_count, count every step before "
          "arbitration, an informal step included. "
          "Grievance and layoff articles are long: do not quote the whole procedure and never paraphrase. "
          "Quote word for word only the one passage that best holds the fields (for grievance, the "
          "definition and the arbitration sentence; for layoff, the order-of-layoff and bumping or recall "
          "rule). Treat sub-rules for grant-funded, temporary or probationary positions as part of the "
          "same group's provision, not as separate items. "
          "If the clause is not in the text, return found=false. "
          "Copy one continuous passage where you can. If you must leave out text in the middle "
          "(for example an unrelated paragraph between two parts), write ... where you left it out; "
          "never join separate parts without the ... mark. Do not copy printed line numbers.")

# Only these kinds of field are checked against the quote for numbers. Dates and
# descriptive text are context, not contract values.
_VALUE_WORDS = ("amount", "percent", "pct", "dollar", "rate", "cap", "value", "increase", "contribution", "cost",
                "days", "hours", "share", "years", "months")   # not "count": counts are tallied from a list, not quoted


def value_text(fields):
    if not isinstance(fields, dict):
        return str(fields or "")
    return " ".join(str(v) for k, v in fields.items()
                    if v is not None and any(w in k.lower() for w in _VALUE_WORDS))


def keyword_text(text):
    """Page text for keyword counting: lowercase, hyphenated line breaks rejoined
    ('retro-\\nactive' -> 'retroactive', but 'one-\\ntime' -> 'one-time') and all other
    whitespace, including line breaks, collapsed to one space, so 'one-time\\npayment'
    matches the keyword 'one-time payment'."""
    t = text.lower()
    t = re.sub(r"([a-z])-[ \t]*\r?\n\s*(?=(time|year|step|term|of|up|on|off|in)\b)", r"\1-", t)
    t = re.sub(r"([a-z])-[ \t]*\r?\n\s*([a-z])", r"\1\2", t)
    return re.sub(r"\s+", " ", t)


def candidate_pages(pages, clause: ClauseType, limit=6):
    scored = []
    for p in pages:
        t = keyword_text(p["text"])
        score = sum(count_keyword(t, k) for k in clause.keywords)
        if score:
            scored.append((score, p))
    scored.sort(key=lambda x: -x[0])
    return [p for _, p in scored[:limit]]


_GROUP_RX = re.compile(r"\bfor\s+((?:(?:the|all|full|part|time|-|[a-z]+-?)\s*){0,4}?"
                       r"(?:employees|faculty|staff|instructors|professionals|librarians|counselors))\b",
                       re.I)


def named_groups(cand, limit=8):
    """Employee groups the candidate pages give their own rule to ('For Professional
    employees, ...'). Only a hint for the model: it must still quote the provision."""
    out = []
    for p in cand:
        for m in _GROUP_RX.finditer(p["text"]):
            g = re.sub(r"\s+", " ", m.group(1)).strip()
            if group_slug(g) != "all" and g.lower() not in (x.lower() for x in out):
                out.append(g)
    return out[:limit]


def build_prompt(clause, cand, exclude=(), groups=()):
    body = "\n\n".join(f"[PDF PAGE {p['pdf_page']}]\n{p['text']}" for p in cand)
    notes = ""
    for ex in exclude:            # (quote, reason) or (quote, reason, group or None)
        q, why, g = (tuple(ex) + (None,))[:3]
        if g:
            notes += (f"\nA reviewer rejected this passage for the {g} group. Do not return it or part "
                      f"of it as the {g} group's provision; it may still be another group's own "
                      f"provision. Reason: {why}\nRejected passage: {q}\n")
        else:
            notes += (f"\nA reviewer rejected this passage for this clause. Do not return it or part of it. "
                      f"Reason: {why}\nRejected passage: {q}\n")
    if groups:          # groups a person named (run_extract.py --groups)
        hint = ("This contract has separate provisions for these employee groups; check each one and "
                "return an item for every group that has its own provision for this clause: "
                f"{', '.join(groups)}.\n")
    else:
        found = named_groups(cand)
        hint = (f"These pages name rules for these groups: {'; '.join(found)}. For each one, check whether "
                f"it has its own provision for this clause and, if so, return it as its own item.\n"
                if found else "")
    allowed = "".join(f"Allowed values for {f}: {', '.join(vals)}.\n" for f, vals in clause.choices)
    return (f"Clause: {clause.label}\nFields: {', '.join(clause.fields)}\n{allowed}{notes}{hint}"
            f"Look only at this text.\n\n{body}")


_ALL = {"", "all", "everyone", "unit", "bargaining unit", "whole unit", "entire unit",
        "all employees", "all unit members", "all members", "all bargaining unit members", "employees"}
_GENERIC_TAIL = ("employees", "employee", "members", "member", "staff", "unit", "group")


def group_slug(name):
    """Short lowercase name for an employee group, so two runs that name the same group
    slightly differently still pair up: 'Professional Employees' -> 'professional',
    'Part-Time Faculty' -> 'part-time faculty', 'the bargaining unit' -> 'all'.
    A '#n' suffix (a second record for one group, e.g. 'all #2') is kept, so 'all #2'
    stays its own group: 'All #2' -> 'all #2', 'Professional Employees #2' -> 'professional #2'."""
    m = re.match(r"^(.*?)\s*#\s*(\d+)\s*$", str(name or ""))
    if m:
        return f"{group_slug(m.group(1))} #{m.group(2)}"
    s = re.sub(r"[^a-z0-9\- ]+", " ", str(name or "").lower())
    s = re.sub(r"\s+", " ", s).strip()
    if s in _ALL:
        return "all"
    s = re.sub(r"^(the|all) ", "", s)
    if s in _ALL:
        return "all"
    words = s.split()
    while len(words) > 1 and words[-1] in _GENERIC_TAIL:
        words.pop()
    if words and len(words[-1]) > 4 and words[-1].endswith("s") and not words[-1].endswith("ss"):
        words[-1] = words[-1][:-1]                      # 'librarians' -> 'librarian'
    s = " ".join(words)
    return "all" if s in _ALL else s


def _items(data):
    """The model's items, accepting the old single-item shape as group 'all'."""
    if not data or not data.get("found"):
        return []
    items = data.get("items")
    if isinstance(items, list):
        return [i for i in items if isinstance(i, dict)]
    if data.get("quote"):
        return [{"group": "all", "pdf_page": data.get("pdf_page"),
                 "quote": data.get("quote"), "fields": data.get("fields")}]
    return []


def _not_found(clause, why):
    return {"clause": clause.key, "group": "all", "status": "not_found", "problems": [why]}


def _record(pages, clause, item, group):
    v = verify(pages, item.get("pdf_page"), item.get("quote") or "", value_text(item.get("fields")))
    printed = next((p["printed_page"] for p in pages if p["pdf_page"] == v["found_on"]), None)
    # The model found something but its quote is not on the page: that is a record for a
    # person to look at, not "not found". Keep the page the model cited so they can check it.
    status = "unverified" if v["status"] == "not_found" else v["status"]
    rec = {"clause": clause.key, "group": group, "group_as_named": item.get("group"),
           "status": status, "pdf_page": v["found_on"],
           "model_page": item.get("pdf_page"), "printed_page": printed,
           "quote": item.get("quote"), "fields": item.get("fields"),
           "gaps": v.get("gaps", False), "spans_to": v.get("spans_to"),
           "problems": list(v["problems"])}
    if v["found_on"] and any(p.get("ocr") for p in pages
                             if v["found_on"] <= p["pdf_page"] <= (v.get("spans_to") or v["found_on"])):
        rec["ocr"] = True
        rec["problems"].append("page read by OCR; check the quote and numbers against the page image")
    fields = item.get("fields") if isinstance(item.get("fields"), dict) else {}
    for f, allowed in clause.choices:      # fixed-list fields, e.g. payment_type
        val = str(fields.get(f) or "").strip().lower()
        if val in allowed:
            rec[f] = val
        elif val or f == "payment_type":
            rec[f] = "other"
            rec["problems"].append(f"{f} '{fields.get(f)}' is not an allowed value; shown as other"
                                   if val else f"{f} missing; shown as other")
        else:
            rec[f] = ""          # other fixed-list fields may be left unstated
    return rec


def extract_clause(pages, clause, llm, exclude=(), groups=()):
    """One model run. Returns a list of records, one per employee group; a single
    not_found record (group 'all') when nothing is found."""
    cand = candidate_pages(pages, clause)
    if not cand:
        return [_not_found(clause, "no candidate pages")]
    reply = llm.complete(SYSTEM, build_prompt(clause, cand, exclude, groups))
    data = parse_json(reply)
    if data is None:
        # An unreadable reply (e.g. cut off at the length limit) is not "nothing found":
        # it goes to a person, and the pair is re-run by --retry.
        why = "model reply could not be read as JSON"
        if getattr(llm, "last_stop", None) == "max_tokens":
            why += " (reply was cut off at the length limit)"
        return [{"clause": clause.key, "group": "all", "status": "error", "problems": [why]}]
    items = _items(data)
    if not items:
        return [_not_found(clause, "model found nothing")]
    out, seen = [], {}
    for it in items:
        g = group_slug(it.get("group"))
        seen[g] = seen.get(g, 0) + 1
        if seen[g] > 1:                 # same group twice in one run: keep both, a person decides
            rec = _record(pages, clause, it, f"{g} #{seen[g]}")
            if clause.key != "one_time_payment":      # one-time payments: several per group are expected
                rec["problems"].append(f"group '{g}' returned more than once in one run")
        else:
            rec = _record(pages, clause, it, g)
        out.append(rec)
    return out


def agree(a, b):
    """Two runs agree if both verified and quote numbers and page match.
    A quote with left-out text ('...') always goes to a person, even if both runs agree.
    So does one from an OCR'd page: a misread number would match itself."""
    if a["status"] != "verified" or b["status"] != "verified":
        return False
    if a.get("gaps") or b.get("gaps") or a.get("ocr") or b.get("ocr"):
        return False
    if a.get("payment_type") != b.get("payment_type"):
        return False
    return a["pdf_page"] == b["pdf_page"] and numbers(a["quote"]) == numbers(b["quote"])


def same_passage(qa, qb):
    """Two quotes are the same passage if, ignoring spacing and punctuation, they are equal
    or one contains the other. Used to pair records the two runs labeled differently."""
    la, lb = loose(qa or ""), loose(qb or "")
    if not la or not lb:
        return False
    return la == lb or la in lb or lb in la


def pair_runs(run_a, run_b):
    """Pair two runs' records by group. A group is 'ok' only if both runs returned it and
    agree(); a group present in only one run goes to review. If the first run found nothing,
    the result is a single not_found record."""
    if len(run_a) == 1 and run_a[0]["status"] == "not_found":
        r = dict(run_a[0], review="not_found", second_run_status="not_found")
        return [r]
    b_by = {r["group"]: r for r in run_b if r["status"] != "not_found"}
    matched = {}
    base = lambda g: re.sub(r"\s*#\d+$", "", g or "")
    for i, a in enumerate(run_a):         # 1) same group name and same passage
        b = b_by.get(a["group"])
        if b is not None and same_passage(a.get("quote"), b.get("quote")):
            del b_by[a["group"]]
            matched[i] = (b, False)
    for i, a in enumerate(run_a):         # 2) same passage under another label ('all' vs 'all #2'
        if i in matched:                  #    is only a different order, not a relabel)
            continue
        b = next((b for b in b_by.values() if same_passage(a.get("quote"), b.get("quote"))), None)
        if b is not None:
            del b_by[b["group"]]          # never match one record to two
            matched[i] = (b, base(b["group"]) != base(a["group"]))
    for i, a in enumerate(run_a):         # 3) leftovers: pair by group name (quotes differ)
        if i not in matched and a["group"] in b_by:
            matched[i] = (b_by.pop(a["group"]), False)
    out = []
    for i, a in enumerate(run_a):
        a = dict(a)
        if i not in matched:
            a["review"], a["second_run_status"] = "needs_review", "missing"
            a["problems"] = a["problems"] + ["group not returned by the second run"]
        else:
            b, relabeled = matched[i]
            a["review"] = "ok" if agree(a, b) else "needs_review"
            a["second_run_status"] = b["status"]
            if relabeled:
                a["problems"] = a["problems"] + [f"second run labeled this group '{b['group']}'"]
            if a.get("payment_type") != b.get("payment_type"):
                a["problems"] = a["problems"] + [f"second run tagged this payment '{b.get('payment_type')}'"]
            for f in set(a) & set(b) & CHOICE_FIELDS - {"payment_type"}:
                if a[f] != b[f]:          # a yes/no the runs disagree on is a disagreement: a person decides
                    a["review"] = "needs_review"
                    a["problems"] = a["problems"] + [f"second run gave {f} '{b[f]}'"]
        out.append(a)
    for b in b_by.values():               # groups only the second run found
        b = dict(b, review="needs_review", second_run_status="only_in_second_run")
        b["problems"] = b["problems"] + ["group returned only by the second run"]
        out.append(b)
    return out


def run_pair(pages, clause, llm, exclude=(), groups=()):
    """Run twice with the same model (the second run is skipped if the first found nothing)."""
    a = extract_clause(pages, clause, llm, exclude, groups)
    if len(a) == 1 and a[0]["status"] == "not_found":
        return pair_runs(a, a)
    return pair_runs(a, extract_clause(pages, clause, llm, exclude, groups))


def extract_checked(pages, clause, llm_a, llm_b):
    """Run twice; anything unverified, disagreeing or missing from one run goes to
    human review. Returns a list of records, one per employee group."""
    return pair_runs(extract_clause(pages, clause, llm_a), extract_clause(pages, clause, llm_b))

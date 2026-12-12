"""Phase 4: alternate-language drafting. Given the other side's proposal for an article and
comparator clauses (contract, page, quote), ask the model for 2-3 counter options. Each option
must quote the comparator clause it borrows from; every quote is checked against that contract's
PDF page with verify(), the same rule the extraction uses. Options are always labeled DRAFT."""
import os

from .llm import parse_json
from .verify import verify

LABEL = "DRAFT - for bargaining team review; not a proposal"

SIDES = {"management": "an employer's bargaining team (management side)", "union": "a union's bargaining team"}
SIDE = SIDES.get(os.environ.get("CC_SIDE", ""), "a public employer's or union's bargaining team")
SYSTEM = f"""You draft alternative contract language for {SIDE}.
Write only from the comparator clauses given. Every option must borrow from at least one of them and
quote the exact words it borrows, copied verbatim, with that clause's contract and PDF page.
Do not invent clauses, numbers or citations. Return JSON only."""


def build_prompt(article, proposal, comparators, n=3):
    clauses = "\n\n".join(f"[{i}] {c['contract']} PDF page {c['pdf_page']}:\n{c['quote']}"
                          for i, c in enumerate(comparators, 1))
    return (f"Article: {article}\n\nThe other side's proposal:\n{proposal}\n\nComparator clauses:\n{clauses}\n\n"
            f"Draft {n} counter options, from closest to the proposal to most protective of the College. Return:\n"
            '{"options": [{"title": "...", "language": "full counter text", "rationale": "one or two sentences",'
            ' "borrowed": [{"contract": "...", "pdf_page": 0, "quote": "verbatim words from that clause"}]}]}')


def check_option(opt, pages_for):
    """Adds checks: one per borrowed quote, and status 'cites checked' only if all are on their page."""
    checks = []
    for b in opt.get("borrowed") or []:
        c = b.get("contract") or ""
        pages = pages_for(c) or pages_for(c + ".pdf")  # the model sometimes drops ".pdf"
        r = verify(pages, int(b.get("pdf_page") or 0), b.get("quote") or "") if pages else {"status": "unknown contract"}
        checks.append({**b, "status": r["status"]})
    opt["checks"] = checks
    opt["status"] = ("no citation" if not checks else
                     "cites checked" if all(c["status"] == "verified" for c in checks) else "citation not on page")
    opt["label"] = LABEL
    return opt


def draft(llm, article, proposal, comparators, pages_for, n=3):
    """[option dicts] or raises ValueError when the model's answer isn't usable JSON."""
    return parse_reply(llm.complete(SYSTEM, build_prompt(article, proposal, comparators, n)), pages_for, n)


def chat_prompt(article, proposal, comparators, n=3):
    """The whole request as one message, for pasting into the user's own chatbot (no API key)."""
    return SYSTEM + "\n\n" + build_prompt(article, proposal, comparators, n)


def parse_reply(text, pages_for, n=3):
    """Options from a model's (or a pasted chatbot's) answer, every borrowed quote checked against its page.
    Raises ValueError when the answer isn't usable JSON."""
    data = parse_json(text or "")
    if not data or not isinstance(data.get("options"), list):
        raise ValueError("model did not return options JSON")
    return [check_option(o, pages_for) for o in data["options"][:n] if isinstance(o, dict)]

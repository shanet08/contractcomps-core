"""Full-text search across the public contracts, and questions answered from the matching pages.

search() needs no model. ask() sends the top matching pages to this copy's model (a paid, metered call) and
asks for an answer that quotes the contract. Every quote it gives is then checked against the cited page with
the same checker the extraction uses: a cite whose quote is not on that page is marked "not found on the page",
and an answer with no checked cite is labelled unverified. Nothing the model says is shown as checked unless the
quote was found."""
import re

from .llm import parse_json
from .verify import normalize, numbers, verify

MAX_PAGES = 12          # pages sent to the model per question
MAX_CHARS = 60000


def terms(query):
    """Quoted phrases stay whole; other words are matched separately. All must be on the page."""
    phrases = re.findall(r'"([^"]+)"', query)
    rest = re.sub(r'"[^"]*"', " ", query)
    return [p.lower() for p in phrases if p.strip()] + [w.lower() for w in re.findall(r"[\w$%.'-]+", rest) if len(w) > 1]


def search(pages_by_file, query, limit=50):
    """[{file, pdf_page, printed_page, score, snippet}] for pages holding every term, best first."""
    ts = terms(query)
    if not ts:
        return []
    hits = []
    for f, pages in pages_by_file.items():
        for p in pages:
            low = p.get("_low")
            if low is None:   # flattened once per page and kept on the cached page, not redone every search
                low = p["_low"] = " ".join(p["text"].split()).lower()
            if all(t in low for t in ts):
                i = low.find(ts[0])
                snippet = " ".join(p["text"].split())[max(0, i - 160): i + 240]
                hits.append({"file": f, "pdf_page": p["pdf_page"], "printed_page": p.get("printed_page"),
                             "score": sum(low.count(t) for t in ts), "snippet": snippet})
    hits.sort(key=lambda h: (-h["score"], h["file"], h["pdf_page"]))
    return hits[:limit]


SYSTEM = """You answer questions about public collective bargaining agreements and Oregon ERB orders and arbitration awards using ONLY the pages given.
Reply with JSON only: {"answer": "...", "cites": [{"file": "...", "pdf_page": N, "quote": "exact words copied from that page"}]}
Every fact in the answer must be backed by a cite whose quote is copied word for word from the page it names.
If the pages do not answer the question, say so in "answer" and give no cites. Do not use outside knowledge."""


def ask(question, pages_by_file, llm, hits=None):
    """{answer, cites: [{file, pdf_page, printed_page, quote, found}], unquoted_numbers, checked: bool, pages_sent}.
    checked = every cite's quote is on its page and every number in the answer is in a checked quote."""
    hits = hits if hits is not None else search(pages_by_file, question)
    sent, size = [], 0
    for h in hits[:MAX_PAGES]:
        text = next(p["text"] for p in pages_by_file[h["file"]] if p["pdf_page"] == h["pdf_page"])
        if size + len(text) > MAX_CHARS:
            break
        sent.append((h["file"], h["pdf_page"], text))
        size += len(text)
    if not sent:
        return {"answer": "No contract page matches these words, so there is nothing to answer from.", "cites": [],
                "unquoted_numbers": [], "checked": False, "pages_sent": 0}
    user = f"Question: {question}\n\n" + "\n\n".join(f"=== file: {f} | pdf_page: {n} ===\n{t}" for f, n, t in sent)
    reply = parse_json(llm.complete(SYSTEM, user)) or {}
    cites = []
    for c in reply.get("cites") or []:
        f, quote = str(c.get("file", "")), str(c.get("quote", ""))
        try:
            n = int(c.get("pdf_page"))
        except (TypeError, ValueError):
            n = None
        pages = pages_by_file.get(f)
        v = verify(pages, n, quote) if pages and n else {"status": "not_found"}
        page = next((p for p in pages or [] if p["pdf_page"] == n), {})
        cites.append({"file": f, "pdf_page": n, "printed_page": page.get("printed_page"), "quote": quote,
                      "found": v["status"] == "verified"})
    answer = str(reply.get("answer") or "The model's reply could not be read.")
    quoted = set().union(*(numbers(c["quote"]) for c in cites if c["found"])) if cites else set()
    unquoted = sorted(set(re.findall(r"\d+(?:\.\d+)?", normalize(answer).replace(",", ""))) - quoted)   # a number in the answer that no checked quote holds
    return {"answer": answer, "cites": cites, "unquoted_numbers": unquoted,
            "checked": bool(cites) and all(c["found"] for c in cites) and not unquoted, "pages_sent": len(sent)}

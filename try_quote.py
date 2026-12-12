"""Usage: python try_quote.py contract.pdf "text to find"
Lists EVERY page where the text appears and marks likely table-of-contents pages."""
import sys
from contractcomps.pdftext import read_pages
from contractcomps.verify import find_all

if len(sys.argv) < 3:
    sys.exit('Usage: python try_quote.py contract.pdf "text to find"')
pages = read_pages(sys.argv[1])
hits = find_all(pages, sys.argv[2])
if not hits:
    sys.exit("NOT FOUND: this exact text is not in the PDF (or the PDF is a scan with no text).")
print(f"Found on {len(hits)} page(s) of {len(pages)}:")
for h in hits:
    flag = "   <- looks like a table of contents" if h["toc"] else ""
    print(f"  PDF page {h['pdf_page']} (printed page {h['printed_page']}){flag}")

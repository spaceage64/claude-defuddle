# book_outline.py — run by defuddle (lib/jobs.py) with uv:
#     uv run --no-project --with pymupdf python book_outline.py PDF   (prints JSON: pages, outline)

import sys, json, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
doc = pymupdf.open(sys.argv[1])
print(json.dumps({'pages': doc.page_count, 'outline': [[l, t, p] for l, t, p in doc.get_toc()]}))

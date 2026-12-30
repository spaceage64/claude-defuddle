# pdf_text.py — run by defuddle (lib/paper_download.py) with uv:
#     uv run --no-project --with pymupdf python pdf_text.py PDF   (prints the text of its first 2 pages)

import sys, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
doc = pymupdf.open(sys.argv[1])
print(''.join(doc[i].get_text() for i in range(min(2, len(doc)))))

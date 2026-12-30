# pdf_compress.py — run by defuddle (lib/pdf_files.py) with uv:
#     uv run --no-project --with pymupdf python pdf_compress.py SRC OUT
# Scans above 160 dpi go to 150 dpi at JPEG quality 75, fonts are trimmed to the characters used.
# Forms and protected files are left alone; the result is only used if pages and text are unchanged.

import sys, pymupdf
src, out = sys.argv[1:3]
pymupdf.TOOLS.mupdf_display_errors(False)
doc = pymupdf.open(src)
if doc.needs_pass or doc.is_encrypted or doc.is_form_pdf:
    sys.exit(3)
doc.rewrite_images(dpi_threshold=160, dpi_target=150, quality=75)
doc.subset_fonts()
doc.save(out, garbage=4, deflate=True)
a, b = pymupdf.open(src), pymupdf.open(out)
if len(a) != len(b) or any(x.get_text() != y.get_text() for x, y in zip(a, b)):
    sys.exit(4)

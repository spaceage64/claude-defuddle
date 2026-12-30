# pdf_ocr.py — run by defuddle (lib/pdf_files.py) with uv:
#     uv run --no-project --with pymupdf python pdf_ocr.py SRC OUT TESSDATA

import sys, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
src, out, tessdata = sys.argv[1:4]
doc = pymupdf.open(src)
font = pymupdf.Font('helv')
done = 0
for page in doc:
    if len(page.get_text('words')) >= 50:       # the page already has a text layer
        continue
    tp = page.get_textpage_ocr(language='eng', dpi=300, full=True, tessdata=tessdata)
    words = page.get_text('words', textpage=tp)
    if not words:
        continue
    tw = pymupdf.TextWriter(page.rect)          # all of a page's text in one go keeps the file small
    for x0, y0, x1, y1, word, *_ in words:
        w = font.text_length(word, fontsize=1)
        size = min((x1 - x0) / w if w else y1 - y0, (y1 - y0) * 1.1)
        tw.append((x0, y1 - (y1 - y0) * 0.2), word, font=font, fontsize=size)
    tw.write_text(page, render_mode=3)          # invisible: searchable and selectable only
    done += 1
if done:
    doc.save(out, garbage=4, deflate=True, clean=True)
print(done)

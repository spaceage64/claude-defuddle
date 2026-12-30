# pdf_prepare.py — run by defuddle (lib/pdf_files.py) with uv:
#     uv run --no-project --with pymupdf python pdf_prepare.py SRC OUT [FIRST-LAST]

import sys, json, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
src, out = sys.argv[1:3]
doc = pymupdf.open(src)                          # opening repairs a damaged cross-reference table
if doc.needs_pass:
    doc.authenticate('')                         # "encrypted" with an empty password
changed = doc.is_repaired or doc.is_encrypted
if len(sys.argv) > 3:                            # --pages: only these pages (1-based, inclusive)
    first, last = map(int, sys.argv[3].split('-'))
    doc.select(list(range(max(first, 1) - 1, min(last, doc.page_count))))
    changed = True
flattened = []
for page in doc:
    r = page.rect
    mx, my = r.width / 2, r.height / 2         # sticking out by more than half the page: not a normal crop
    boxes = [i['bbox'] for i in page.get_image_info()] + [d['rect'] for d in page.get_drawings()]
    if any(b[2] - b[0] > 1 and b[3] - b[1] > 1
           and (b[0] < r.x0 - mx or b[1] < r.y0 - my or b[2] > r.x1 + mx or b[3] > r.y1 + my) for b in boxes):
        # Graphics far outside the page (e.g. a cover cut from a two-page spread) can make marker lose
        # every following page. Keep the text as it is and replace the graphics by an image of their
        # visible part: render them from a copy without text, then remove them from the page.
        # Unrotated while doing so, so the image goes back the way it was rendered
        rotation = page.rotation
        page.set_rotation(0)
        r = page.rect
        tmp = pymupdf.open()
        tmp.insert_pdf(doc, from_page=page.number, to_page=page.number)
        tmp[0].add_redact_annot(tmp[0].rect)
        tmp[0].apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                text=pymupdf.PDF_REDACT_TEXT_REMOVE)
        pix = tmp[0].get_pixmap(dpi=200)
        page.add_redact_annot(r)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED, text=pymupdf.PDF_REDACT_TEXT_NONE)
        page.insert_image(r, pixmap=pix, overlay=False)
        page.set_rotation(rotation)
        flattened.append(page.number + 1)
if changed or flattened:
    doc.save(out, garbage=3, deflate=True)
print(json.dumps({'repaired': bool(doc.is_repaired), 'flattened': sorted(flattened), 'saved': bool(changed or flattened)}))

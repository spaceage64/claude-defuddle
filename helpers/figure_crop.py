# figure_crop.py — run by defuddle (lib/latex_md.py) with uv:
#     uv run --no-project --with pymupdf python figure_crop.py PDF OUT_DIR FIGURE_NUMBERS_JSON

import sys, json, re, collections, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
src, out_dir, numbers = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
doc = pymupdf.open(src)
sizes = collections.Counter()
for page in doc:
    for b in page.get_text('dict')['blocks']:
        for l in b.get('lines', []):
            for sp in l['spans']:
                sizes[round(sp['size'], 1)] += len(sp['text'])
body = sizes.most_common(1)[0][0] if sizes else 10

def region_above(page, cap):
    # the drawings above a caption, with the text between them (sub-captions, labels), up to body text
    W, H = page.rect.width, page.rect.height
    left, right = (0, W) if cap.width > 0.55 * W else ((0, W / 2 + 5) if cap.x1 <= W / 2 + 20 else (W / 2 - 5, W))
    col = right - left
    inside = lambda r: r.y1 <= cap.y0 + 3 and r.x0 >= left - 5 and r.x1 <= right + 5
    margin = lambda r: r.y1 < 0.08 * H or r.y0 > 0.92 * H
    lines = [d for d in page.get_drawings()     # without the rules of a running header or footer
             if not (margin(d['rect']) and d['rect'].height < 2 and d['rect'].width > 0.3 * W)]
    items = [(r, 'drawing') for r in page.cluster_drawings(drawings=lines) if inside(r) and not (r.height < 2 and r.width > 0.5 * W)]
    items += [(pymupdf.Rect(i['bbox']), 'drawing') for i in page.get_image_info() if inside(pymupdf.Rect(i['bbox']))]
    headers = []
    for b in page.get_text('dict')['blocks']:
        r = pymupdf.Rect(b['bbox'])
        if b['type'] != 0 or not inside(r) or r.y1 > cap.y0 - 1:
            continue
        spans = [sp for l in b['lines'] for sp in l['spans'] if sp['text'].strip()]
        size = max(spans, key=lambda sp: len(sp['text']))['size'] if spans else 0
        beside = any(d.y0 < r.y1 - 2 and r.y0 + 2 < d.y1 for d, k in items if k == 'drawing')   # at a drawing's height
        prose = size >= body - 0.3 and not beside
        prose = prose or re.match(r'\s*(?:Figure|Fig\.?|Table)\s*\d+\s*[.:|\u2014\u2013-]',   # another float's caption
                                  ''.join(sp['text'] for sp in spans[:3]), re.I) is not None
        framed = any(d.contains(r) for d, k in items if k == 'drawing')     # text in a drawn box
        if margin(r) and not any(d.intersects(r) for d, k in items if k == 'drawing'):
            headers.append(r)                                              # running header or footer
            continue
        items.append((r, 'body' if prose and not framed else 'text'))
    region = None
    for r, kind in sorted(items, key=lambda it: -it[0].y1):
        if r.y1 < (region.y0 if region else cap.y0) - 30 or kind == 'body':
            break
        region = r if region is None else region | r
    if region is None or not any(k == 'drawing' and r.intersects(region) for r, k in items) or region.height < 10:
        return None
    region = (region + (-3, -3, 3, 3)) & page.rect
    for h in headers:
        if h.y1 < 0.5 * H and h.y1 > region.y0:
            region.y0 = h.y1 + 2             # and the rule under it
    return region

found = {}
for n in numbers:
    pat = re.compile(r'^\s*(?:Figure|Fig\.?)\s*' + str(n) + r'\s*[.:|—–-]', re.I)
    for page in doc:
        caps = [pymupdf.Rect(b[:4]) for b in page.get_text('blocks') if b[6] == 0 and pat.match(b[4])]
        region = next((r for r in (region_above(page, c) for c in caps) if r), None)
        if region:
            break
    if not region:
        continue
    out = pymupdf.open()
    p = out.new_page(width=region.width, height=region.height)
    p.show_pdf_page(p.rect, doc, page.number, clip=region)
    path = f'{out_dir}/drawn-figure-{n}.pdf'
    out.save(path)
    found[n] = path
print(json.dumps(found))

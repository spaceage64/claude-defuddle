"""PDF files: OCR, compression and keeping the original."""

import json, os, re, shutil, subprocess, sys, tempfile
from lib.config import ENABLE_PDF_COMPRESSION, OCR_PDF
from lib import pdf_convert
from lib.web import ladder


_PDF_OCR = '''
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
'''

def _tessdata_dir():
    """Folder with Tesseract's language data (TESSDATA_PREFIX, else what tesseract reports), or None."""
    if os.environ.get('TESSDATA_PREFIX'):
        return os.environ['TESSDATA_PREFIX']
    try:
        out = subprocess.run(['tesseract', '--list-langs'], capture_output=True, text=True, timeout=20)
        m = re.search(r'"([^"]+)"', out.stdout + out.stderr)
        return m.group(1) if m else None
    except (OSError, subprocess.SubprocessError):
        return None

_PDF_PREPARE = '''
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
'''


def _prepare_pdf(path, out, pages=None):
    """Write a copy of the PDF that converts reliably to out, and return its path; the original is
    returned when nothing needs fixing (or uv is missing). Repairs damaged files, opens PDFs locked with
    an empty password, and trims graphics far outside the page to their visible part (text untouched)."""
    if not shutil.which('uv'):
        return path
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c',
                            _PDF_PREPARE, path, out] + ([pages] if pages else []),
                           capture_output=True, text=True, timeout=600)
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return path
    if info.get('repaired'):
        print('Repaired the PDF\'s file structure before converting', file=sys.stderr)
    if info.get('flattened'):
        pages = info['flattened']
        print(f'Page{"s" if len(pages) > 1 else ""} {", ".join(map(str, pages))} {"have" if len(pages) > 1 else "has"} '
              'graphics far outside the page: trimmed them to the visible part', file=sys.stderr)
    return out if info.get('saved') and os.path.exists(out) else path


def _ocr_pdf(path):
    """Add an invisible OCR text layer to the pages of a PDF that have no text (scans), in place.
    The scan images are left untouched, so the file only grows by the text (a few KB per page)."""
    words = pdf_convert._pdf_text_words(path) or 0
    try:
        m = re.search(r'^Pages:\s+(\d+)', subprocess.run(['pdfinfo', path], capture_output=True,
                                                         text=True).stdout, re.M)
        pages = int(m.group(1)) if m else 0
    except Exception:
        pages = 0
    if pages and words / pages >= 50:
        return                                          # has a text layer already
    if not shutil.which('tesseract') or not shutil.which('uv'):
        print('The PDF has no text layer; install tesseract (and uv) to add one with OCR_PDF.', file=sys.stderr)
        return
    tessdata = _tessdata_dir()
    if not tessdata:
        return
    print('Adding an OCR text layer to the PDF...', file=sys.stderr, flush=True)
    out = path + '.ocr.pdf'
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c', _PDF_OCR,
                            path, out, tessdata], capture_output=True, text=True, timeout=3600)
        done = int((r.stdout.strip().splitlines() or ['0'])[-1])
        if done and os.path.exists(out):
            os.replace(out, path)
            print(f'Added an OCR text layer to {done} page{"s" if done != 1 else ""}', file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    finally:
        if os.path.exists(out):
            os.remove(out)

_PDF_COMPRESS = '''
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
'''


def _compress_pdf(path):
    """Compress a saved PDF in place with PyMuPDF, run through uv so nothing has to be installed.
    Skips silently without uv, and keeps the original if the result isn't smaller."""
    if not shutil.which('uv'):
        return
    path = os.path.abspath(path)
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'compressed.pdf')
        try:
            r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c', _PDF_COMPRESS, path, out],
                               capture_output=True, cwd=tmp, timeout=600)
        except Exception:
            return
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) < os.path.getsize(path):
            before, after = os.path.getsize(path), os.path.getsize(out)
            shutil.move(out, path)
            print(f'Compressed the PDF: {before / 1e6:.1f} → {after / 1e6:.1f} MB')


def original_pdf_bytes(source=None, meta=None):
    """The original PDF's bytes: from source (URL or local path), else the PDF build_paper found (meta)."""
    meta = meta or {}
    data = None if source else meta.get('pdf')
    source = source or meta.get('pdf_url')
    if data is None and source and os.path.isfile(source):
        with open(source, 'rb') as f:
            data = f.read()
    elif data is None and source:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'original.pdf')
            try:
                ladder.fetch_pdf(source, path, 120)
                with open(path, 'rb') as f:
                    data = f.read()
            except Exception:
                data = None
    return data if data and b'%PDF' in data[:1024] else None


def save_original_pdf(save_dir, filename, source=None, meta=None):
    """--keep-pdf: save the original PDF next to the note as {filename}.pdf.
    source is the PDF's URL or local path; without one, the PDF build_paper found (meta) is used."""
    data = original_pdf_bytes(source, meta)
    if not data:
        print('WARNING: the original PDF could not be saved — the note was saved without it.', file=sys.stderr)
        return
    pdf_path = os.path.join(save_dir, f'{filename}.pdf')
    with open(pdf_path, 'wb') as f:
        f.write(data)
    print(f'Saved the original PDF as {filename}.pdf next to the note')
    if OCR_PDF:
        _ocr_pdf(pdf_path)
    if ENABLE_PDF_COMPRESSION:
        _compress_pdf(pdf_path)

"""PDF files: OCR, compression and keeping the original."""

import json, os, re, shutil, subprocess, sys, tempfile
from lib.config import ENABLE_PDF_COMPRESSION, OCR_PDF
from lib import pdf_convert, programs
from lib.web import ladder


# pdf ocr: helpers/pdf_ocr.py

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

# pdf prepare: helpers/pdf_prepare.py


def _prepare_pdf(path, out, pages=None):
    """Write a copy of the PDF that converts reliably to out, and return its path; the original is
    returned when nothing needs fixing (or uv is missing). Repairs damaged files, opens PDFs locked with
    an empty password, and trims graphics far outside the page to their visible part (text untouched)."""
    if not shutil.which('uv'):
        return path
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', 
                            programs.helper('pdf_prepare.py'), path, out] + ([pages] if pages else []),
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
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python',  programs.helper('pdf_ocr.py'),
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

# pdf compress: helpers/pdf_compress.py


def _compress_pdf(path):
    """Compress a saved PDF in place with PyMuPDF, run through uv so nothing has to be installed.
    Skips silently without uv, and keeps the original if the result isn't smaller."""
    if not shutil.which('uv'):
        return
    path = os.path.abspath(path)
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'compressed.pdf')
        try:
            r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python',  programs.helper('pdf_compress.py'), path, out],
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

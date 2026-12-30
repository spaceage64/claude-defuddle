"""Papers' PDFs: open copies, the shadow library and the Downloads folder."""

import os, re, shlex, shutil, subprocess, sys, time, unicodedata
from urllib.parse import quote, urlparse
from lib.config import SHADOW_BASE_URL, SHADOW_WAIT
from lib import jobs, paper_meta, vault
from lib.web import ladder


def openalex_free(doi):
    """Free copies of a paper according to OpenAlex: (direct PDF links, page with the free
    version or None). The page is for publishers that block scripts but show the PDF in a browser."""
    data = paper_meta._get_json(f'https://api.openalex.org/works/doi:{quote(doi)}?select=open_access,best_oa_location,locations')
    if not data or not (data.get('open_access') or {}).get('is_oa'):
        return [], None
    locs = [data.get('best_oa_location') or {}] + [l for l in data.get('locations') or [] if l.get('is_oa')]
    pdfs = list(dict.fromkeys(l['pdf_url'] for l in locs if l.get('pdf_url')))
    page = next((l.get('landing_page_url') or l.get('pdf_url') for l in locs if l.get('landing_page_url') or l.get('pdf_url')), None)
    return pdfs, page

PDF_ORIGINAL_NAME = ''   # file name of the PDF as it was found (server, Downloads, local file): 'filename' field

def _set_pdf_name(name):
    global PDF_ORIGINAL_NAME
    PDF_ORIGINAL_NAME = os.path.basename(name or '').strip()

def _download_pdf(url, tmp_dir, name='free.pdf'):
    """Download a PDF link; the path if it really is a PDF, else None."""
    path = os.path.join(tmp_dir, name)
    _, server_name = ladder.fetch_pdf(url, path, 60)
    try:
        with open(path, 'rb') as f:
            ok = f.read(5) == b'%PDF-' and os.path.getsize(path) > 1000
    except OSError:
        ok = False
    if ok:
        _set_pdf_name(server_name)
    return path if ok else None

def fetch_doi_pdf(doi, tmp_dir):
    """Try to download PDF by following a DOI redirect."""
    pdf_path = os.path.join(tmp_dir, 'paper.pdf')
    ctype, server_name = ladder.fetch_pdf(f'https://doi.org/{doi}', pdf_path, 20)
    if 'pdf' in ctype.lower() and \
            os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 1000:
        _set_pdf_name(server_name)
        return pdf_path
    return None

_PDF_TEXT = """
import sys, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
doc = pymupdf.open(sys.argv[1])
print(''.join(doc[i].get_text() for i in range(min(2, len(doc)))))
"""

def _pdf_first_pages_text(path):
    """Text of the first two pages: pdftotext, else PyMuPDF via uv, else a raw byte scan."""
    cmds = []
    if shutil.which('pdftotext'):
        cmds.append(['pdftotext', '-l', '2', '-q', path, '-'])
    if shutil.which('uv'):
        cmds.append(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c', _PDF_TEXT, path])
    for cmd in cmds:
        try:
            text = subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
            if text.strip():
                return text
        except (OSError, subprocess.SubprocessError):
            pass
    with open(path, 'rb') as f:
        raw = f.read(65536)
    return b' '.join(re.findall(rb'[\x20-\x7e]{4,}', raw)).decode('ascii', errors='ignore')

# IEEE's legacy symbol codes in Crossref metadata (/spl phi/ = φ, /spl times/ = ×); Greek letters
# are looked up by their Unicode name, other codes here
_IEEE_SYMBOLS = {'times': '×', 'infin': '∞', 'le': '≤', 'les': '≤', 'ge': '≥', 'ges': '≥', 'ne': '≠',
                 'plusmn': '±', 'deg': '°', 'sim': '~', 'ap': '≈', 'approx': '≈', 'equiv': '≡', 'cong': '≅',
                 'rarr': '→', 'larr': '←', 'harr': '↔', 'sqrt': '√', 'sum': '∑', 'prod': '∏', 'int': '∫',
                 'partial': '∂', 'nabla': '∇', 'isin': '∈', 'cup': '∪', 'cap': '∩', 'forall': '∀',
                 'exist': '∃', 'micro': 'µ', 'middot': '·', 'prop': '∝', 'ell': 'ℓ', 'dagger': '†',
                 'ndash': '–', 'mdash': '—', 'varphi': 'ϕ', 'vartheta': 'ϑ', 'epsiv': 'ε'}


def ieee_symbols(text):
    """Text with IEEE's /spl name/ codes as the characters they stand for (unknown codes dropped)."""
    def symbol(m):
        name = m.group(1)
        try:
            return unicodedata.lookup(f'GREEK {"CAPITAL" if name[0].isupper() else "SMALL"} LETTER {name.upper()}')
        except KeyError:
            return _IEEE_SYMBOLS.get(name.lower(), '')
    if '/spl' not in text:
        return text
    return re.sub(r'\s{2,}', ' ', re.sub(r'/spl\s+(\w+)/', symbol, text)).strip()


def _title_words_in(title, text, gap=2):
    """True when the title's words (letters and digits) appear in order in text, with at most gap
    other words between two of them: a symbol written differently (φ, ϕ, /spl phi/) doesn't block it."""
    words = [w for w in re.findall(r'[a-z0-9]+', vault._slug(title)) if len(w) > 1]
    page = re.findall(r'[a-z0-9]+', vault._slug(text))
    if len(words) < 4:
        return False
    for start in (i for i, w in enumerate(page) if w == words[0]):
        pos = start
        for w in words[1:]:
            nxt = next((j for j in range(pos + 1, min(pos + 2 + gap, len(page))) if page[j] == w), None)
            if nxt is None:
                break
            pos = nxt
        else:
            return True
    return False


def _ocr_fold(text):
    """Text for comparing IDs read by OCR: lower case, no white space, and the letters OCR mixes up
    with digits (O/0, l/I/1) made the same on both sides (SO965-9978(96)… = S0965-9978(96)…)."""
    return re.sub(r'\s+', '', text.lower()).translate(str.maketrans('oli', '011'))


def _pdf_matches(text, doi, title):
    """True when the text of a PDF's first pages carries this DOI (also as OCR misreads it, or only its
    long part after the prefix, like an Elsevier PII), or else this title (also when the page cuts it off
    after most of its words)."""
    text = text.lower()
    if _ocr_fold(doi) in _ocr_fold(text):
        return True
    # Older papers print only the part after the publisher's prefix: Elsevier's PII (S0965-9978(96)00051-8)
    suffix = doi.split('/', 1)[-1]
    if len(re.sub(r'\W', '', suffix)) >= 12 and re.search(r'\d{4}', suffix) and _ocr_fold(suffix) in _ocr_fold(text):
        return True
    # Letters and digits only: survives line breaks and hyphenation in the title
    title = ieee_symbols(title or '')
    key = re.sub(r'[^a-z0-9]', '', vault._slug(title))
    if (len(key) >= 15 and key in re.sub(r'[^a-z0-9]', '', vault._slug(text))) or _title_words_in(title, text):
        return True
    words = [w for w in re.findall(r'[a-z0-9]+', vault._slug(title)) if len(w) > 1]
    least = max(6, -(-len(words) * 3 // 5))   # a cut-off title: its first 60% of words, at least 6
    return any(_title_words_in(' '.join(words[:k]), text) for k in range(len(words) - 1, least - 1, -1))

_SHADOW_SITE = re.compile(r'sci-?hub|libgen|library\.lol|annas-archive|z-lib|zlibrary|booksc|1lib|singlelogin|libstc|nexus', re.I)


def _known_site(url):
    """' (site)' for a page's site in progress messages: arxiv.org, rfc-editor.org, a publisher; '' for a
    shadow (SHADOW_BASE_URL's site, or one of the known ones), which the messages leave out."""
    host = urlparse(url or '').netloc.lower().removeprefix('www.')
    shadow = urlparse(SHADOW_BASE_URL or '').netloc.lower().removeprefix('www.')
    if not host or (shadow and (host == shadow or host.endswith('.' + shadow))) or _SHADOW_SITE.search(host):
        return ''
    return f' ({host})'


def _strip_download_attrs(path):
    """Remove what the browser attached to a download: macOS extended attributes (where from,
    quarantine, download date), Linux user.* attributes, Windows' Zone.Identifier stream."""
    try:
        if sys.platform == 'darwin':
            subprocess.run(['xattr', '-c', path], capture_output=True, timeout=10)
        elif sys.platform == 'win32':
            os.remove(path + ':Zone.Identifier')
        elif hasattr(os, 'listxattr'):
            for attr in os.listxattr(path):
                if attr.startswith('user.'):
                    os.removexattr(path, attr)
    except (OSError, subprocess.SubprocessError):
        pass


def _claim_download(path, doi, label):
    """The PDF found in Downloads for this DOI, first thing: renamed to the DOI
    (10.1080_14697688.2014.917806.pdf; -2, -3… when taken) and download attributes stripped.
    Prints its path ('PDF for DOI … ready: <path>'), so the agent can read it before the note is
    done; afterwards the note and its PDF copy in the vault replace it. The 'filename' field keeps
    the name only for the free version (the publisher's own name); a shadow's name isn't the
    original. Returns the new path (the old one when renaming fails)."""
    _set_pdf_name('' if label == 'shadow' else os.path.basename(path))
    folder, stem = os.path.dirname(path), re.sub(r'[^\w.-]', '_', doi, flags=re.ASCII)
    for n in range(1, 100):
        new = os.path.join(folder, f'{stem}{f"-{n}" if n > 1 else ""}.pdf')
        if os.path.normcase(new) == os.path.normcase(path):
            break
        if os.path.exists(new):
            continue
        try:
            os.rename(path, new)
            path = new
        except OSError:
            pass
        break
    _strip_download_attrs(path)
    print(f'PDF for DOI {doi} ready: {path}', file=sys.stderr, flush=True)
    return path


def wait_for_shadow_pdf(doi, title='', url=None, label='shadow'):
    """Open the shadow page (or another page: url, label) in the browser and wait for the user to save the PDF.

    Shadows sit behind JavaScript browser checks (e.g. DDoS-Guard) that curl
    can't pass, so the download happens in the user's browser. Returns the path of the
    new PDF in the downloads folder whose first pages show this DOI (or title), or None
    after SHADOW_WAIT (0: no limit). PDFs of other papers are skipped, so several runs can wait at
    once; in a batch, PDFs saved since the batch started count too, and one that is already there
    is used without opening the browser.
    Partial downloads (.crdownload, .part, .download) are ignored. The PDF found stays in the
    downloads folder, stripped of its download attributes and renamed to its DOI (_claim_download).
    """
    import webbrowser
    jobs._release_slot()   # no converting while waiting for the user; build_paper takes a slot again
    url    = url or f'{SHADOW_BASE_URL.rstrip("/")}/{doi}'
    folder = vault.downloads_dir()
    if not os.path.isdir(folder):
        print(f'Downloads folder not found: {folder} (set DOWNLOADS_DIR).', file=sys.stderr)
        print(f'Download the PDF for DOI {doi} manually and pass the local file to defuddle.', file=sys.stderr)
        return None
    start  = time.time()
    since  = min(start, float(os.environ.get('DEFUDDLE_BATCH_START') or start))
    before = set(os.listdir(folder))
    # Saved already (in a batch, while other links ran): use it without opening the browser
    for name in sorted(before):
        path = os.path.join(folder, name)
        try:
            if not name.lower().endswith('.pdf') or os.path.getmtime(path) < since or os.path.getsize(path) <= 1000 \
                    or any(n in before for n in (name + '.part', name + '.crdownload', name + '.download')):
                continue
            with open(path, 'rb') as f:
                if f.read(5) != b'%PDF-':
                    continue
        except OSError:
            continue
        if _pdf_matches(_pdf_first_pages_text(path), doi, title):
            print(f'Found {name} in {folder} (saved earlier)', file=sys.stderr)
            return _claim_download(path, doi, label)
    limit  = f'{SHADOW_WAIT // 60} min' if SHADOW_WAIT >= 120 else f'{SHADOW_WAIT} s'
    # The DOI, not the page's address: the address is only for the browser (run_batch sums these lines up)
    home = os.path.expanduser('~')
    shown = '~' + folder[len(home):] if folder.startswith(home + os.sep) else folder
    print(f'Browser opened for DOI {doi} — save the PDF to {shown}; ' + (f'waiting up to {limit}...'
          if SHADOW_WAIT else 'waiting until it appears...'), file=sys.stderr, flush=True)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    sizes, checked = {}, {}
    while not SHADOW_WAIT or time.time() < start + SHADOW_WAIT:
        time.sleep(2)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not name.lower().endswith('.pdf'):
                continue
            path = os.path.join(folder, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if name in before and st.st_mtime < since:
                continue
            if any(n in names for n in (name + '.part', name + '.crdownload', name + '.download')):
                continue
            # Firefox creates the final name empty while writing .part; wait for a stable size
            if st.st_size > 1000 and sizes.get(name) == st.st_size:
                key = (st.st_size, st.st_mtime)
                if checked.get(name) == key:
                    continue
                checked[name] = key
                with open(path, 'rb') as f:
                    if f.read(5) != b'%PDF-':
                        continue
                text = _pdf_first_pages_text(path)
                if _pdf_matches(text, doi, title):
                    print(f'Found {name}', file=sys.stderr)
                    return _claim_download(path, doi, label)
                other = paper_meta.extract_doi_from_pdf_text(text)
                why   = f'it is a different paper (DOI {other})' if other else f'no DOI {doi} or matching title on its first pages'
                print(f'Skipping {name}: {why}', file=sys.stderr, flush=True)
                print(f'  If it is this paper after all, stop this run and pass it in by hand:\n'
                      f'  defuddle.py {shlex.quote(path)} --doi {doi}' + ('' if SHADOW_WAIT else
                      '  (still waiting for another PDF: no time limit)'), file=sys.stderr, flush=True)
            sizes[name] = st.st_size
    print(f'No PDF for DOI {doi} appeared in {folder} within {limit}.', file=sys.stderr)
    if checked:
        print('If one of the skipped PDFs is this paper, pass its path to defuddle.', file=sys.stderr)
    return None

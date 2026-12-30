"""Papers: recognising them and finding their DOI and metadata."""

import html, json, os, random, re, shutil, subprocess, sys, time
from urllib.parse import quote, unquote, urljoin, urlparse
from lib.config import CRAWLER_AGENT, ENABLE_PDF, SHADOW_BASE_URL
from lib import books, paper_download, vault
from lib.web import http, ladder


# ---------------------------------------------------------------------------
# Academic paper support (DOI / arXiv)
# ---------------------------------------------------------------------------

def is_pdf_url(url):
    """True for URLs or local paths ending in .pdf that aren't already handled as papers."""
    path = url if os.path.isabs(url) else urlparse(url).path
    return url in _PDF_URLS or (path.lower().endswith('.pdf') and not is_paper_url(url))

def extract_doi_from_pdf_text(text):
    """Scan text (e.g. first PDF page) for a DOI. Returns the bare DOI string or None."""
    # Match URL-formatted DOIs first (doi.org/..., dx.doi.org/...), then plain 10.xxxx/...
    patterns = [
        r'https?://(?:dx\.)?doi\.org/(10[.][0-9]{4,}(?:[.][0-9]+)*/(?:(?!["&\'<>])\S)+)',
        r'\b(10[.][0-9]{4,}(?:[.][0-9]+)*/(?:(?!["&\'<>])\S)+)\b',
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            return m.group(1).rstrip('.,;')
    return None

def is_paper_url(url):
    return (
        bool(re.match(r'https?://(dx\.)?doi\.org/', url)) or
        bool(re.match(r'https?://(www\.)?arxiv\.org/abs/', url)) or
        is_shadow_url(url) or
        is_ssrn_url(url) or
        is_academia_url(url)
    )

def is_academia_url(url):
    return bool(re.match(r'https?://(www\.)?academia\.edu/\d+', url))

def is_ssrn_url(url):
    return bool(re.search(r'ssrn\.com.*(abstract_id|abstract)=(\d+)', url, re.IGNORECASE))

def extract_ssrn_doi(url):
    m = re.search(r'(?:abstract_id|abstract)=(\d+)', url, re.IGNORECASE)
    return f'10.2139/ssrn.{m.group(1)}' if m else None

# Publisher and paper-index pages. Most carry the DOI in the URL; Elsevier uses a PII
# (looked up in Crossref, as ScienceDirect blocks scripts), Nature an article ID under
# 10.1038, and NCBI, OpenAlex and Semantic Scholar their own IDs (looked up in their
# APIs). For the rest, the page's citation_doi meta tag is read.
PAPER_SITES = (
    'sciencedirect.com', 'cell.com', 'thelancet.com',                            # Elsevier
    'link.springer.com', 'nature.com', 'biomedcentral.com', 'springeropen.com',  # Springer Nature
    'onlinelibrary.wiley.com', 'hindawi.com',                                    # Wiley
    'tandfonline.com', 'journals.sagepub.com', 'mdpi.com', 'frontiersin.org',
    'ieeexplore.ieee.org', 'pubs.acs.org', 'academic.oup.com', 'cambridge.org',
    'journals.plos.org', 'journals.lww.com', 'dl.acm.org', 'degruyter.com',
    'emerald.com', 'iopscience.iop.org', 'journals.aps.org', 'pubs.aip.org',
    'pubs.rsc.org', 'science.org', 'pnas.org', 'jstor.org', 'bmj.com',
    'jamanetwork.com', 'nejm.org', 'annualreviews.org', 'pubsonline.informs.org',
    'aeaweb.org', 'journals.uchicago.edu', 'direct.mit.edu', 'worldscientific.com',
    'epubs.siam.org', 'royalsocietypublishing.org', 'muse.jhu.edu', 'karger.com',
    'thieme-connect.com', 'brill.com',
    'nber.org', 'ncbi.nlm.nih.gov', 'europepmc.org', 'biorxiv.org', 'medrxiv.org',  # indexes and preprints
    'openalex.org', 'semanticscholar.org',
    'rfc-editor.org', 'ietf.org',                                                 # RFCs (Internet standards)
)

# Page-type suffixes publishers append after the DOI (/full, /abstract, .pdf, ...)
_DOI_TAIL = re.compile(r'(?:/(?:full|abstract|abs|pdf|epdf|pdfdirect|html|fulltext|summary|meta'
                       r'|references|figures|suppl)|\.(?:full|abstract|pdf|full-text))+$', re.IGNORECASE)

# Meta tags that carry a page's own DOI or PDF link (Google Scholar's citation_* tags,
# also used by university repositories such as DSpace, EPrints and Zenodo)
_DOI_META = ('citation_doi', 'bepress_citation_doi', 'prism.doi', 'dc.identifier', 'dcterms.identifier')
_PDF_META = ('citation_pdf_url', 'bepress_citation_pdf_url')
_PDF_URLS = set()   # PDF links without a .pdf extension, found in meta tags (see academic_target)

def _html_meta_tags(page):
    """<meta> tags of an HTML page in the form of defuddle's metaTags."""
    tags = []
    for tag in re.findall(r'<meta\b[^>]*>', page, re.IGNORECASE):
        attrs = {k.lower(): html.unescape(v) for k, _, v in re.findall(r'([\w:.-]+)\s*=\s*(["\'])(.*?)\2', tag)}
        tags.append({'name': attrs.get('name'), 'property': attrs.get('property'), 'content': attrs.get('content')})
    return tags

def _meta_values(tags, names):
    """Contents of the meta tags with these names, in the order of the names."""
    for name in names:
        for t in tags or []:
            if (t.get('name') or t.get('property') or '').lower() == name and t.get('content'):
                yield t['content'].strip()

def doi_from_meta(tags):
    """The page's own DOI from its meta tags, or None."""
    for value in _meta_values(tags, _DOI_META):
        m = re.search(r'10\.\d{4,9}/[^\s"<>]+', unquote(value))
        if m:
            return m.group(0).rstrip('.')
    return None

def academic_target(tags, page_url):
    """For a scholarly page (citation_* meta tags): its doi.org URL, else its PDF URL, else None."""
    doi = doi_from_meta(tags)
    if doi:
        return f'https://doi.org/{doi}'
    pdf = next(_meta_values(tags, _PDF_META), None)
    if pdf and ENABLE_PDF:
        pdf = urljoin(page_url, pdf)
        _PDF_URLS.add(pdf)
        return pdf
    return None

# RFC links on the RFC Editor and IETF sites: /rfc/rfc6298(.html|.txt), /info/rfc6298, /doc/(html/)rfc6298
_RFC_PATH = re.compile(r'/(?:rfc|info|doc(?:/html)?)/rfc(\d+)\b', re.IGNORECASE)


def is_paper_site(url):
    p    = urlparse(url)
    host = p.netloc.lower().split(':')[0]
    if host.endswith(('rfc-editor.org', 'ietf.org')):   # only RFCs there, not drafts or other pages
        return bool(_RFC_PATH.search(unquote(p.path)))
    return any(host == d or host.endswith('.' + d) for d in PAPER_SITES)

_MONTHS = [('january', 'jan'), ('february', 'feb'), ('march', 'mar'), ('april', 'apr'), ('may',),
           ('june', 'jun'), ('july', 'jul'), ('august', 'aug'), ('september', 'sept', 'sep'),
           ('october', 'oct'), ('november', 'nov'), ('december', 'dec')]


def _date_in_text(date, text):
    """True when a YYYY-MM-DD date is written in text (ISO, 24-02-2026, 02/24/2026, 24 February 2026,
    February 24, 2026)."""
    y, m, d = date.split('-')
    mi, di = int(m), int(d)
    num = rf'0?{di}[-/.]0?{mi}[-/.]{y}|0?{mi}/0?{di}/{y}|{y}-{m}-{d}'
    names = '|'.join(_MONTHS[mi - 1])
    words = rf'\b0?{di}\.?\s+(?:{names})\.?\s+{y}|\b(?:{names})\.?\s+0?{di}(?:st|nd|rd|th)?,?\s+{y}'
    return bool(re.search(rf'(?<!\d)(?:{num})(?!\d)|{words}', text, re.I))


def _pdf_meta_people_date(path, text):
    """Author(s) and creation date from the PDF's metadata (pdfinfo), kept only when the document
    backs them up: a name whose last name appears in it, a date written out in it. Editor names
    ('Microsoft Word', 'Owner'), user names and dates of exporting or scanning are dropped."""
    if not shutil.which('pdfinfo'):
        return [], ''
    try:
        out = subprocess.run(['pdfinfo', '-isodates', path], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return [], ''
    field = lambda k: m.group(1).strip() if (m := re.search(rf'^{k}:\s*(.+)$', out, re.M)) else ''
    seen = (text[:6000] + '\n' + text[-3000:]).lower()   # title page and signature
    raw = field('Author')
    parts = re.split(r'\s*;\s*|\s+(?:and|&)\s+', raw)
    if len(parts) == 1 and raw.count(',') == 1:           # "Hemert, Albert van" -> "Albert van Hemert"
        last, first = (p.strip() for p in raw.split(','))
        if first and len(last.split()) <= 2 and len(first.split()) <= 3:
            parts = [f'{first} {last}']
    elif len(parts) == 1 and ',' in raw and all(len(p.split()) >= 2 for p in raw.split(',')):
        parts = [p.strip() for p in raw.split(',')]
    authors = []
    for name in parts:
        words = name.split()
        if (2 <= len(words) <= 4 and all(re.fullmatch(r"[^\W\d_][\w.'’-]*", w) for w in words)
                and not re.search(r'microsoft|windows|adobe|acrobat|owner|admin|user|unknown|author', name, re.I)
                and len(words[-1]) > 1 and words[-1].lower() in seen):
            authors.append(name)
    date = field('CreationDate')[:10]
    if not (re.fullmatch(r'\d{4}-\d{2}-\d{2}', date) and _date_in_text(date, text)):
        date = ''
    return authors, date

def _pdf_meta_title(path, raw=False):
    """The PDF's own Title metadata (pdfinfo), unless it is empty, a file name or an ID
    (raw=True returns it as is)."""
    if not shutil.which('pdfinfo'):
        return ''
    try:
        out = subprocess.run(['pdfinfo', path], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ''
    m = re.search(r'^Title:\s*(.+)$', out, re.M)
    title = m.group(1).strip() if m else ''
    if raw:
        return title
    if len(title) < 10 or re.match(r'(PII|DOI)\b', title, re.I) or re.search(r'\.(pdf|docx?|tex|dvi)$|^Microsoft Word|^untitled', title, re.I):
        return ''
    return title

def _pdf_first_line_title(path):
    """The first line of the PDF's text layer when it reads like a title (2–15 words, no closing full stop,
    not a page number, date or link), or ''. Marker can drop a title at the top of a page as a page header
    ('Nasdaq’s List of Fifth Character Symbol Suffixes')."""
    line = next((l.strip() for l in paper_download._pdf_first_pages_text(path).splitlines() if l.strip()), '')
    words = line.split()
    if not 2 <= len(words) <= 15 or line.endswith('.') or re.search(r'https?://|www\.|@|^page\b|^\d', line, re.I) \
            or len(re.findall(r'\d', line)) > 6:   # a stamp or reference number ('Release 2002/01/11 : CIA-RDP84-…')
        return ''
    return line if any(len(w) >= 4 and w.isalpha() for w in words) else ''

def _title_on_pages(title, text):
    """True when this title appears in the text (letters and digits only, so line breaks don't matter)."""
    key = re.sub(r'[^a-z0-9]', '', vault._slug(title or ''))
    return len(key) >= 15 and key in re.sub(r'[^a-z0-9]', '', vault._slug(text or ''))

def _crossref_hit_on_pages(item, text):
    """True when a Crossref search result is this PDF: its title is on the pages, and a short title
    (under 4 words, like the book chapters 'Table of Contents' or 'Frequently Asked Questions', which
    any manual carries) only with one of its authors' surnames on the pages too."""
    title = _crossref_text(' '.join(item.get('title') or []))
    if not _title_on_pages(title, text):
        return False
    if len([w for w in re.findall(r'[a-z0-9]+', vault._slug(title)) if len(w) > 1]) >= 4:
        return True
    page = set(re.findall(r'[a-z0-9]+', vault._slug(text or '')))
    return any(len(s) > 2 and s in page for a in item.get('author') or []
               for s in re.findall(r'[a-z0-9]+', vault._slug(a.get('family', ''))))

def crossref_doi_for_pdf(text, hint='', name=''):
    """DOI for a PDF without a printed one: search Crossref with its title (or first-page
    text) and accept a result only if that result's title appears on the PDF's first pages.
    name: the PDF's file name; publishers' download names carry an ID (Elsevier
    1-s2.0-{PII}-main.pdf, SSRN ssrn-{id}.pdf, arXiv {id}v2.pdf)."""
    m = re.match(r'1-s2\.0-(S?[0-9X]{16,17})', name or '', re.I)
    if m:
        pii = m.group(1).upper()
        doi = _crossref_pii_doi(pii if pii.startswith('S') else 'S' + pii) or _crossref_pii_doi(pii.lstrip('S'))
        if doi:
            return doi
    m = re.match(r'ssrn[-_](?:id)?(\d{4,8})\b', name or '', re.I)
    if m and _title_on_pages((get_paper_metadata(f'10.2139/ssrn.{m.group(1)}') or {}).get('title', ''), text):
        return f'10.2139/ssrn.{m.group(1)}'
    m = re.match(r'(\d{4}\.\d{4,5})(?:v\d+)?\.pdf$', name or '', re.I)
    if m:
        # An arXiv copy of a published paper: the journal's DOI (with Crossref's metadata) when arXiv
        # or DataCite names one and its title is on the PDF, else the arXiv DOI
        journal = _get_paper_metadata_arxiv(m.group(1)).get('journal_doi', '')
        if journal and _title_on_pages((get_paper_metadata(journal) or {}).get('title', ''), text):
            return journal
        return f'10.48550/arXiv.{m.group(1)}'
    # Elsevier PIIs, e.g. 0304-405X(81)90020-9 (often the PDF's Title) or S0304405X14001548
    for src in (hint, text):
        m = re.search(r'\b(S?\d{4}-?\d{3}[\dX]\(\d\d\)\d{5}-?[\dX]|S\d{4}\d{3}[\dX]\d{8}[\dX])', src or '')
        if m:
            doi = _crossref_pii_doi(re.sub(r'[^0-9A-Za-z]', '', m.group(1)).upper())
            if doi:
                return doi
    clean_hint = '' if re.match(r'(PII|DOI)\b', hint or '', re.I) else hint
    for query in dict.fromkeys(q for q in (clean_hint, re.sub(r'\s+', ' ', text or '')[:300]) if q and q.strip()):
        msg = _crossref(f'works?query.bibliographic={quote(query)}&rows=5&select=DOI,title,author')
        hits = [item['DOI'] for item in (msg or {}).get('items', []) if _crossref_hit_on_pages(item, text)]
        if hits:
            # Several versions (working paper, journal article): prefer the one whose DOI
            # ends in the file name, e.g. hhx084.pdf -> 10.1093/rfs/hhx084
            stem = os.path.splitext(name or '')[0].lower()
            named = [h for h in hits if len(stem) >= 5 and h.lower().rsplit('/', 1)[-1].endswith(stem)]
            return (named or hits)[0]
    return None

def _crossref(path, max_time=15):
    """GET a Crossref API path and return its 'message', or None. Retried with a growing, random wait:
    the public API allows only 3 requests at a time and answers more (a batch's parallel runs) with
    429 Too Many Requests, without a Retry-After; it also occasionally doesn't answer."""
    for attempt in range(6):
        try:
            r = http.curl(f'https://api.crossref.org/{path}', '-H', f'User-Agent: {CRAWLER_AGENT}',
                     '-w', '\n%{http_code}', max_time=max_time)
            body, _, status = r.stdout.decode('utf-8', errors='replace').rpartition('\n')
            if status in ('400', '404'):   # unknown DOI or bad query: asking again won't help
                return None
            return json.loads(body)['message']
        except Exception:
            if attempt < 5:
                time.sleep(min(2 ** attempt, 10) * (0.5 + random.random()))
    print(f'Crossref did not answer for {path}', file=sys.stderr)
    return None

def _get_json(url):
    """GET a JSON API, or None."""
    try:
        r = http.curl(url, '-A', CRAWLER_AGENT)
        return json.loads(r.stdout.decode('utf-8', errors='replace'))
    except Exception:
        return None

def _ncbi_doi(path):
    """DOI for a PubMed, PMC or Europe PMC article page, via NCBI's APIs, or None."""
    m = re.search(r'\b(PMC\d+)', path, re.IGNORECASE)
    if m:
        data = _get_json('https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/'
                         f'?ids={m.group(1).upper()}&format=json&tool=defuddle')
        recs = (data or {}).get('records') or [{}]
        return recs[0].get('doi')
    m = re.match(r'/(?:article/MED/|abstract/MED/)?(\d{5,9})\b', path, re.IGNORECASE)
    if m:
        data = _get_json('https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi'
                         f'?db=pubmed&id={m.group(1)}&retmode=json&tool=defuddle')
        ids = ((data or {}).get('result') or {}).get(m.group(1), {}).get('articleids', [])
        return next((i['value'] for i in ids if i.get('idtype') == 'doi'), None)
    return None

def _index_doi(host, path):
    """DOI for an OpenAlex or Semantic Scholar work page, or None (arXiv papers get their arXiv DOI)."""
    if host.endswith('openalex.org'):
        m = re.search(r'\b(W\d+)', path)
        data = _get_json(f'https://api.openalex.org/works/{m.group(1)}?select=doi,ids') if m else None
        doi = (data or {}).get('doi') or ''
        return re.sub(r'^https?://doi\.org/', '', doi) or None
    m = re.search(r'\b([0-9a-f]{40})\b', path)
    if m:
        data = _get_json(f'https://api.semanticscholar.org/graph/v1/paper/{m.group(1)}?fields=externalIds')
        ids = (data or {}).get('externalIds') or {}
        if ids.get('DOI'):
            return ids['DOI']
        if ids.get('ArXiv'):
            return f'10.48550/arXiv.{ids["ArXiv"]}'
    return None

def _crossref_pii_doi(pii):
    """DOI for an Elsevier PII via Crossref's alternative-id field, or None."""
    msg = _crossref(f'works?filter=alternative-id:{pii}&rows=1&select=DOI')
    return msg['items'][0]['DOI'] if msg and msg.get('items') else None

def _mdpi_doi(path):
    """MDPI: /{issn}/{volume}/{issue}/{article} -> 10.3390/{journal code}{vv}{ii}{aaaa}.
    The journal code (e.g. 'su') comes from any DOI of that journal in Crossref."""
    m = re.match(r'/(\d{4}-\d{3}[\dX])/(\d+)/(\d+)/(\d+)', path)
    if not m:
        return None
    issn, vol, issue, art = m.groups()
    msg  = _crossref(f'journals/{issn}/works?rows=1&select=DOI')
    code = re.match(r'10\.3390/([a-z]+)', msg['items'][0]['DOI']) if msg and msg.get('items') else None
    if not code:
        return None
    doi = f'10.3390/{code.group(1)}{int(vol):02d}{int(issue):02d}{int(art):04d}'
    return doi if _crossref(f'works/{doi}') else None

def paper_site_doi(url):
    """DOI for a publisher article page (see PAPER_SITES), or None."""
    p      = urlparse(url)
    path   = unquote(p.path)
    target = path + ('?' + unquote(p.query) if p.query else '')
    m = re.search(r'\b(10\.\d{4,9}/[^?#&\s]+)', target)
    if m:
        doi = _DOI_TAIL.sub('', m.group(1)).rstrip('/.')
        return re.sub(r'v\d+$', '', doi) if doi.startswith('10.1101/') else doi   # bioRxiv versions
    host = p.netloc.lower()
    if host.endswith(('rfc-editor.org', 'ietf.org')):
        # RFCs (see _RFC_PATH) -> 10.17487/RFC6298
        m = _RFC_PATH.search(path)
        if m:
            return f'10.17487/RFC{int(m.group(1))}'
    if host.endswith('nber.org'):
        m = re.search(r'/(w\d{3,6})\b', path)
        if m:
            return f'10.3386/{m.group(1)}'
    if host.endswith(('ncbi.nlm.nih.gov', 'europepmc.org')):
        return _ncbi_doi(path)
    if host.endswith(('openalex.org', 'semanticscholar.org')):
        return _index_doi(host, path)
    # Elsevier: /pii/S1703494920300384, or Cell/Lancet style S0092-8674(11)00127-9
    m = (re.search(r'/pii/([A-Z0-9]+)', path, re.IGNORECASE) or
         re.search(r'/(S\d{4}-?\d{3}[\dX]\(\d\d\)\d{5}-?[\dX])', path, re.IGNORECASE))
    if m:
        doi = _crossref_pii_doi(re.sub(r'[^0-9A-Za-z]', '', m.group(1)).upper())
        if doi:
            return doi
    if p.netloc.lower().endswith('nature.com'):
        m = re.match(r'/articles/([A-Za-z0-9.\-]+)$', path)
        if m:
            return f'10.1038/{m.group(1)}'
    if p.netloc.lower().endswith('mdpi.com'):
        doi = _mdpi_doi(path)
        if doi:
            return doi
    if p.netloc.lower().endswith('jstor.org'):
        # Many (not all) JSTOR items are registered as 10.2307/{stable id}
        m = re.match(r'/stable/(?:pdf/)?(\d+)', path)
        if m and _crossref(f'works/10.2307/{m.group(1)}'):
            return f'10.2307/{m.group(1)}'
    page, _ = ladder.fetch_page(url)
    doi = doi_from_meta(_html_meta_tags(page))
    if doi:
        return doi
    m = re.search(r'"doi"\s*:\s*"(10\.\d{4,9}/[^"]+)"', page)   # IEEE Xplore page metadata
    return m.group(1) if m else None

def extract_academia_pdf_url(url):
    """Fetch an Academia.edu page and return (pdf_url, doi). Either may be None."""
    result = http.curl(url, '-A', 'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)')
    html = result.stdout.decode('utf-8', errors='replace')
    pdf_url = None
    for pattern in [
        r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']',
        r'"pdf_url"\s*:\s*"([^"]+)"',
        r'href=["\']([^"\']+\.pdf(?:[^"\']*)?)["\']',
    ]:
        m = re.search(pattern, html, re.IGNORECASE)
        if m:
            pdf_url = m.group(1)
            break
    doi = None
    m = re.search(r'<meta[^>]+name=["\']citation_doi["\'][^>]+content=["\']([^"\']+)["\']', html, re.IGNORECASE)
    if not m:
        m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_doi["\']', html, re.IGNORECASE)
    if m:
        doi = m.group(1).strip()
    return pdf_url, doi

def is_shadow_url(url):
    return bool(SHADOW_BASE_URL) and url.startswith(SHADOW_BASE_URL.rstrip('/'))

def extract_doi_from_shadow(url):
    path = url[len(SHADOW_BASE_URL.rstrip('/')):].lstrip('/')
    return path if path.startswith('10.') else None

def extract_doi(url):
    m = re.match(r'https?://(?:dx\.)?doi\.org/(.+)', url)
    return m.group(1) if m else None

def extract_arxiv_id_from_doi(doi):
    m = re.search(r'arXiv\.(\d{4}\.\d{4,5})', doi, re.IGNORECASE)
    return m.group(1) if m else None

def extract_arxiv_id_from_url(url):
    m = re.search(r'arxiv\.org/abs/(\d{4}\.\d{4,5}(?:v\d+)?)', url)
    return m.group(1) if m else None

def _arxiv_datacite(arxiv_id):
    """An arXiv paper's metadata from DataCite, which registers arXiv's DOIs: title, authors, year
    and the DOI of the published version (journal_doi), or {}. The fallback when the arXiv API is busy
    (it answers 429/503 under load)."""
    try:
        r = http.curl(f'https://api.datacite.org/dois/10.48550/arxiv.{arxiv_id}', max_time=15)
        a = json.loads(r.stdout or b'{}')['data']['attributes']
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {}
    authors = []
    for c in a.get('creators') or []:
        name = f'{c.get("givenName", "")} {c.get("familyName", "")}'.strip() or c.get('name', '')
        if ',' in name and not c.get('givenName'):
            last, first = name.split(',', 1)
            name = f'{first.strip()} {last.strip()}'
        if name := _clean_author(name):
            authors.append(name)
    dates = {d.get('dateType'): d.get('date', '') for d in a.get('dates') or []}
    version = next((r['relatedIdentifier'] for r in a.get('relatedIdentifiers') or []
                    if r.get('relationType') == 'IsVersionOf' and r.get('relatedIdentifierType') == 'DOI'), '')
    return {'title': re.sub(r'\s+', ' ', ((a.get('titles') or [{}])[0].get('title') or '')).strip(), 'authors': authors,
            'published': (dates.get('Submitted') or str(a.get('publicationYear') or ''))[:10],
            'journal': '', 'doi': f'10.48550/arXiv.{arxiv_id}', 'journal_doi': version}


def _get_paper_metadata_arxiv(arxiv_id):
    """Fetch paper metadata from the arXiv API (Atom feed), else from DataCite."""
    try:
        import xml.etree.ElementTree as ET
        result = http.curl(f'https://export.arxiv.org/api/query?id_list={arxiv_id}', max_time=10)
        root = ET.fromstring(result.stdout.decode('utf-8', errors='replace'))
        ns = {'atom': 'http://www.w3.org/2005/Atom',
              'arxiv': 'http://arxiv.org/schemas/atom'}
        entry = root.find('atom:entry', ns)
        if entry is None:
            return _arxiv_datacite(arxiv_id)
        title = (entry.findtext('atom:title', '', ns) or '').strip().replace('\n', ' ')
        authors = []
        for a in entry.findall('atom:author', ns):
            name = _clean_author(a.findtext('atom:name', '', ns) or '')
            if name:
                authors.append(name)
        published = (entry.findtext('atom:published', '', ns) or '')[:10]
        journal_ref = (entry.findtext('arxiv:journal_ref', '', ns) or '').strip()
        if not title:
            return _arxiv_datacite(arxiv_id)
        return {'title': title, 'authors': authors, 'published': published,
                'journal': journal_ref, 'doi': f'10.48550/arXiv.{arxiv_id}',
                'journal_doi': (entry.findtext('arxiv:doi', '', ns) or '').strip()}
    except Exception:
        return _arxiv_datacite(arxiv_id)   # busy (429/503 is not XML) or unreachable

_NAME_PARTICLES = {'van', 'von', 'der', 'den', 'de', 'del', 'della', 'di', 'da', 'du', 'la', 'le', 'ten', 'ter'}

def _clean_author(name):
    """Tidy an author name from Crossref/arXiv: 'A.Craig' -> 'A. Craig', and names in
    capitals ('ROBERT A. SCHWARTZ') -> 'Robert A. Schwartz' (keeping McX, O'X, van der)."""
    name = re.sub(r'\s+', ' ', name).strip()
    name = re.sub(r'\b([A-Z])\.(?=[A-Z][a-z])', r'\1. ', name)
    letters = [c for c in name if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        def word(w, first):
            if not first and w.lower() in _NAME_PARTICLES:
                return w.lower()
            w = '-'.join(p[:1] + p[1:].lower() for p in w.split('-'))
            return re.sub(r"^(Mc|O')([a-z])", lambda m: m.group(1) + m.group(2).upper(), w)
        name = ' '.join(word(w, i == 0) for i, w in enumerate(name.split()))
    return name

def _crossref_text(text):
    """A Crossref title without its markup: <i>, <b>, <sub>, <sup>, <scp>, MathML and the like, with
    the space Crossref leaves before a small-caps part (C <scp>oz</scp> -> Coz)."""
    text = re.sub(r'(?<=\b[A-Z])\s+(?=<scp>)', '', text or '')   # also a line break and indent before it
    text = html.unescape(re.sub(r'<[^>]+>', '', text))
    return re.sub(r'\s+', ' ', text).strip()


# Title case for titles registered in capitals: small words stay lower case except first, last and
# after a colon; abbreviations (no vowel, a digit, or listed) stay in capitals
_TITLE_SMALL = {'a', 'an', 'the', 'and', 'but', 'or', 'nor', 'for', 'so', 'yet', 'as', 'at', 'by', 'from', 'in',
                'into', 'of', 'off', 'on', 'onto', 'per', 'to', 'up', 'upon', 'via', 'with', 'vs', 'versus', 'than'}
_TITLE_ABBREVIATIONS = {'ARMA', 'ARIMA', 'GARCH', 'ARCH', 'VAR', 'VAR(1)', 'VWAP', 'TWAP', 'ETF', 'ETFS', 'OU', 'US', 'USA',
                        'UK', 'EU', 'NYSE', 'NASDAQ', 'IPO', 'CEO', 'CAPM', 'APT', 'OLS', 'GMM', 'PCA', 'NBER', 'IMF', 'ECB',
                        'FX', 'OTC', 'LOB', 'HFT', 'TCP', 'IP', 'HTTP', 'API', 'CPU', 'GPU', 'SQL', 'NUMA', 'SIMD', 'AI', 'ML',
                        'II', 'III', 'IV', 'VI', 'VII', 'VIII', 'IX', 'XI', 'XII', 'PDE', 'SDE', 'ODE', 'MCMC', 'LSTM',
                        'ISO', 'IEC', 'ANSI', 'NISO', 'DIN', 'EN', 'NEN', 'BS', 'ASTM', 'IEEE', 'ITU', 'IETF', 'RFC', 'UN'}


def title_case(title):
    """A title written entirely in capitals ('OPTIMAL MEAN REVERSION TRADING WITH TRANSACTION COSTS') or in
    lower case (Crossref subtitles) in title case ('Optimal Mean Reversion Trading with Transaction
    Costs'); any other title unchanged."""
    letters = [c for c in title if c.isalpha()]
    lower = len(letters) >= 8 and sum(c.islower() for c in letters) == len(letters)   # all lower case (a subtitle)
    if not lower and (len(letters) < 8 or sum(c.isupper() for c in letters) < 0.9 * len(letters)):
        return title
    if len([w for w in re.findall(r'[A-Za-z]{4,}', title) if w.upper() not in _TITLE_ABBREVIATIONS]) < 2:
        return title      # mostly codes and numbers (DIN EN ISO 3166-1:2007): not a sentence
    words = title.split(' ')
    out = []
    for i, word in enumerate(words):
        bare = re.sub(r'^\W+|\W+$', '', word)
        after_colon = i > 0 and re.search(r'[:—–?!]$', words[i - 1])
        def part(w, small_ok):
            core = re.sub(r'\W', '', w)
            if core.upper() in _TITLE_ABBREVIATIONS or re.search(r'\d', core) or (len(core) > 1 and not re.search(r'[AEIOUY]', core.upper())):
                return w.upper()
            if small_ok and core.lower() in _TITLE_SMALL:
                return w.lower()
            return re.sub(r'[A-Za-z][^\W\d_]*', lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), w, count=1) \
                if re.match(r'\W*[A-Za-z]', w) else w.lower()
        small_ok = 0 < i < len(words) - 1 and not after_colon and bool(bare)
        out.append('/'.join('-'.join(part(w, small_ok and j == 0 and '-' not in word and '/' not in word)
                                     for j, w in enumerate(piece.split('-'))) for piece in word.split('/')))
    return ' '.join(out)


def get_paper_metadata(doi):
    """Fetch paper metadata from CrossRef API, with arXiv API fallback."""
    # For arXiv DOIs (10.48550/arXiv.XXXX), use the arXiv API directly
    arxiv_id = extract_arxiv_id_from_doi(doi)
    if arxiv_id:
        return _get_paper_metadata_arxiv(arxiv_id)
    try:
        work = _crossref(f'works/{doi}', max_time=10)
        if not isinstance(work, dict):
            return {}
        title = title_case(_crossref_text(' '.join(work.get('title', ['']))))
        # Crossref keeps a subtitle apart ('Coz' + 'finding code that counts with causal profiling')
        subtitle = title_case(_crossref_text(' '.join(work.get('subtitle') or [])))
        if subtitle and subtitle.lower() not in title.lower():
            title = f'{title.rstrip(":")}{"" if title.endswith(("?", "!")) else ":"} {subtitle}'
        title = re.sub('[\u2010\u2011]', '-', title)   # Crossref's Unicode hyphens
        title = paper_download.ieee_symbols(title)                      # IEEE titles: 'The /spl phi/ accrual…'
        authors = []
        for a in work.get('author', []):
            name = _clean_author(f'{a.get("given", "")} {a.get("family", "")}')
            if name:
                authors.append(name)
        date_parts = (work.get('published') or work.get('issued') or {}).get('date-parts', [[]])[0]
        if len(date_parts) >= 3:
            pub_date = f'{date_parts[0]:04d}-{date_parts[1]:02d}-{date_parts[2]:02d}'
        elif len(date_parts) == 2:
            pub_date = f'{date_parts[0]:04d}-{date_parts[1]:02d}'
        elif len(date_parts) == 1:
            pub_date = str(date_parts[0])
        else:
            pub_date = ''
        container = work.get('container-title', [])
        journal = _crossref_text(container[0]) if container else work.get('publisher', '')
        issns = sorted(work.get('issn-type') or [], key=lambda i: i.get('type') != 'print')
        return {'title': title, 'authors': authors, 'published': pub_date,
                'journal': journal, 'doi': doi, 'type': work.get('type', ''), 'isbns': work.get('ISBN') or [],
                'issns': [i['value'] for i in issns if i.get('value')] or work.get('ISSN') or []}
    except Exception:
        return {}

def find_arxiv_id(doi):
    """Look up arXiv preprint for a DOI via Semantic Scholar."""
    try:
        result = http.curl(f'https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}?fields=externalIds', max_time=10)
        data = json.loads(result.stdout.decode('utf-8', errors='replace'))
        return data.get('externalIds', {}).get('ArXiv')
    except Exception:
        return None


def valid_issn(text):
    """text as a checked ISSN 'NNNN-NNNC' (ISO 3297: mod-11 check digit, X for 10), or ''."""
    d = re.sub(r'[^0-9Xx]', '', text or '').upper()
    if not re.fullmatch(r'\d{7}[\dX]', d):
        return ''
    check = (11 - sum(int(c) * w for c, w in zip(d[:7], range(8, 1, -1))) % 11) % 11
    return f'{d[:4]}-{d[4:]}' if d[7] == ('X' if check == 10 else str(check)) else ''


def paper_isbn(meta, content=''):
    """The ISBN of the book or proceedings a paper appeared in, hyphenated ISBN-13: Crossref's, else an
    'ISBN …' line near the start of the document (conference papers print it). '' when none is valid."""
    candidates = list(meta.get('isbns') or []) + re.findall(r'\bISBN(?:-1[03])?[:\s]+([\d][\d -]{8,16}[\dXx])\b', content[:6000])
    found = books.isbn13s(candidates[:5]) if candidates else []
    return found[0][1] if found else ''


def paper_issn(doi, meta, content=''):
    """The ISSN of a paper's journal or series: OpenAlex's ISSN-L (the linking ISSN that covers
    the print and online editions), else Crossref's print or electronic ISSN, else an 'ISSN:' line
    near the start of the document itself. '' when none is known."""
    if re.fullmatch(r'10\.17487/rfc\d+', doi, re.IGNORECASE):
        return '2070-1721'                        # the RFC series, which Crossref lists only for some
    try:
        if not doi:
            raise ValueError('no DOI')
        r = http.curl(f'https://api.openalex.org/works/doi:{quote(doi, safe="/")}?select=primary_location', '-A', CRAWLER_AGENT, max_time=15)
        source = (json.loads(r.stdout or b'{}').get('primary_location') or {}).get('source') or {}
        if issn := valid_issn(source.get('issn_l') or ''):
            return issn
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        pass
    for candidate in meta.get('issns') or []:
        if issn := valid_issn(candidate):
            return issn
    m = re.search(r'\bISSN[:\s]+(\d{4}\s*-?\s*\d{3}[\dXx])\b', content[:6000])
    return valid_issn(m.group(1)) if m else ''

"""Paper notes: from LaTeX, a PDF or a full-text page."""

import base64, html, os, re, shutil, sys, tempfile
from urllib.parse import urljoin, urlparse
from lib.config import ENABLE_PAPER, MIN_WORDS, SHADOW_BASE_URL
from lib import (
    books, jobs, latex_md, llm, mdtext, notes, paper_download, paper_md, paper_meta, pdf_clean,
    pdf_convert, pdf_files, pdf_note, rfcs, vault)
from lib.web import checks, http, ladder, parse


FULLTEXT_MIN_WORDS = 1500   # a web page counts as a document's full text from this length on

# Links to a document's own full text on its landing page: "HTML", "Full text", "Plain Text"…
_FULLTEXT_LINK = re.compile(r'^(?:(?:compact |full |plain )?(?:html|text|txt)|full[ -]?text(?: \(?html\)?)?|'
                            r'read (?:online|full text)|view (?:full )?(?:text|html|article))$', re.I)


# Crossref types whose landing page, when it's not free, shows an abstract (often with the reference
# list) rather than the work itself: there only explicit full-text links count, not the page
_ARTICLE_TYPES = {'journal-article', 'proceedings-article', 'book-chapter', 'book', 'monograph',
                  'edited-book', 'reference-entry', 'posted-content'}


def fulltext_from_page(page_url, allow_self=True):
    """Full text of a document that is published as a web page instead of a PDF (RFCs, reports,
    open-access HTML articles): the page's citation_fulltext_html_url tag or a same-site link
    labelled HTML / Full text / Plain text, else (allow_self) the page itself, parsed like a web
    page. Only a result of FULLTEXT_MIN_WORDS words or more counts (an abstract page stays below)."""
    page, page_url = ladder.fetch_page(page_url, max_time=20)   # after redirects (doi.org -> publisher), for relative links
    links = re.findall(r'<meta[^>]+name=["\']citation_fulltext_html_url["\'][^>]+content=["\']([^"\']+)', page, re.I)
    links += [href for href, label in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page, re.I | re.S)
              if _FULLTEXT_LINK.match(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', html.unescape(label))).strip())]
    site = lambda u: '.'.join(urlparse(u).netloc.split('.')[-2:])
    links = [u for u in dict.fromkeys(urljoin(page_url, html.unescape(l)) for l in links) if site(u) == site(page_url)]
    # HTML first (it keeps the links), plain text next, the free page itself last
    for link in sorted(links, key=lambda u: u.lower().endswith('.txt')) + ([page_url] if allow_self else []):
        d = parse.parse_page(page, page_url) if link == page_url else parse.parse_page(*ladder.fetch_page(link))
        if checks.usable(d) and d.get('wordCount', 0) >= FULLTEXT_MIN_WORDS:
            return dict(d, content=plain_text_document(d.get('content') or ''), url=link,
                        source=link if link != page_url else '')
    return None


def plain_text_document(content):
    """A page that is essentially preformatted text (an RFC, a .txt document) as one text block:
    its code blocks (often one per printed page) are joined and the page chrome around them is
    dropped. Other pages are returned unchanged."""
    blocks = re.findall(r'^```[^\n]*\n(.*?)\n```[ \t]*$', content, re.S | re.M)
    if blocks and sum(len(b.split()) for b in blocks) >= 0.8 * len(content.split()):
        return '```text\n' + '\n'.join(b.rstrip() for b in blocks) + '\n```'
    return content


def build_paper(url, project, created, pdf_file=None, converted=None):
    """Fetch an academic paper and build an Obsidian note.
    pdf_file: a PDF of this paper already at hand (e.g. a local file whose first page
    named the DOI); used instead of downloading one.
    converted: (markdown, images, method) of pdf_file, when it was already converted."""
    doi      = paper_meta.extract_doi(url)
    arxiv_id = paper_meta.extract_arxiv_id_from_url(url)
    if doi and not arxiv_id:
        arxiv_id = paper_meta.extract_arxiv_id_from_doi(doi)

    # arxiv.org/abs links have no DOI: their LaTeX \author block can hold e-mails and affiliations
    meta = paper_meta.get_paper_metadata(doi) if doi else paper_meta._get_paper_metadata_arxiv(arxiv_id) if arxiv_id else {}

    if not arxiv_id and doi and not converted:   # a converted PDF needs no preprint
        print('Checking for arXiv preprint...', file=sys.stderr)
        arxiv_id = paper_meta.find_arxiv_id(doi)
    if converted:
        arxiv_id = None
        if arxiv_id:
            print(f'Found arXiv preprint: {arxiv_id}', file=sys.stderr)

    content     = ''
    images_dict = {}
    method      = ''
    bbl_key_map = {}
    pdf_path    = None
    # RFCs: the RFC Editor's HTML as markdown with its links (falls back to the text version below)
    rfc = re.fullmatch(r'10\.17487/rfc(\d+)', doi or '', re.IGNORECASE)
    if rfc and not converted:
        print(f'Converting RFC {int(rfc.group(1))} from the RFC Editor HTML...', file=sys.stderr)
        if md := rfcs.rfc_markdown(int(rfc.group(1))):
            content, method, meta['web_text'] = md, 'web', True
            meta['fulltext_url'] = rfcs._RFC_HTML.format(int(rfc.group(1)))
            arxiv_id = None
    with tempfile.TemporaryDirectory() as tmp_dir:
        if arxiv_id:
            if not shutil.which('pandoc'):
                print('pandoc not found — install with: brew install pandoc', file=sys.stderr)
                print('Falling back to PDF path...', file=sys.stderr)
                arxiv_id = None
            else:
                print(f'Downloading arXiv LaTeX source ({arxiv_id})...', file=sys.stderr)
                tex_path = latex_md.get_arxiv_latex(arxiv_id, tmp_dir)
                if tex_path:
                    latex_meta = pdf_clean._metadata_from_latex(tex_path)
                    if pdf_clean._fuller_names(meta.get('authors') or [], latex_meta.get('authors') or []):
                        meta['authors'] = latex_meta['authors']   # 'Rama Cont' instead of Crossref's 'R. Cont'
                    for k, v in latex_meta.items():
                        if v and not meta.get(k):
                            meta[k] = v
                    if doi:
                        meta['doi'] = doi
                    print('Converting LaTeX → Markdown via pandoc...', file=sys.stderr)
                    arxiv_pdf = []
                    def _arxiv_pdf():
                        # the paper's PDF, for figures drawn in LaTeX: downloaded once, when needed
                        if not arxiv_pdf:
                            path = os.path.join(tmp_dir, 'arxiv.pdf')
                            ctype, _ = ladder.fetch_pdf(f'https://arxiv.org/pdf/{arxiv_id}', path, 60)
                            arxiv_pdf.append(path if 'pdf' in ctype.lower() and os.path.isfile(path)
                                             and os.path.getsize(path) > 1000 else None)
                        return arxiv_pdf[0]
                    content = latex_md.latex_to_markdown(tex_path, tmp_dir, _arxiv_pdf)
                    if content:
                        content = paper_md.fix_paper_markdown(content, latex=True)
                        method  = 'arxiv'
                        meta['pdf_url'] = f'https://arxiv.org/pdf/{arxiv_id}'
                        # Collect figure files from the source dir (and its subfolders, e.g. figures/)
                        # before tmp_dir is cleaned up, keyed by their path relative to it. PDF/EPS
                        # figures are rendered to PNG/JPG by download_images → finalize_image.
                        _IMG_EXT = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.pdf', '.eps', '.ps'}
                        src_dir = os.path.dirname(tex_path)
                        for _root, _dirs, _files in os.walk(src_dir):
                            for _fname in _files:
                                if os.path.splitext(_fname)[1].lower() in _IMG_EXT:
                                    _full = os.path.join(_root, _fname)
                                    _rel = os.path.relpath(_full, src_dir).replace(os.sep, '/')
                                    try:
                                        with open(_full, 'rb') as _f:
                                            images_dict[_rel] = base64.b64encode(_f.read()).decode()
                                    except Exception:
                                        pass
                        # Build citation key → number map from .bbl if present
                        bbl_key_map = {}
                        for _fname in os.listdir(src_dir):
                            if _fname.endswith('.bbl'):
                                try:
                                    with open(os.path.join(src_dir, _fname), encoding='utf-8', errors='replace') as _f:
                                        _bbl = _f.read()
                                    _keys = re.findall(r'\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}', _bbl)
                                    bbl_key_map = {k: i + 1 for i, k in enumerate(_keys)}
                                except Exception:
                                    pass
                                break

        if not content:
            pdf_path = pdf_file
            if not pdf_path and arxiv_id:
                print(f'Trying arXiv PDF ({arxiv_id})...', file=sys.stderr)
                arxiv_pdf_url = f'https://arxiv.org/pdf/{arxiv_id}'
                arxiv_pdf_path = os.path.join(tmp_dir, 'arxiv.pdf')
                ctype, server_name = ladder.fetch_pdf(arxiv_pdf_url, arxiv_pdf_path, 30)
                if 'pdf' in ctype.lower() and \
                        os.path.exists(arxiv_pdf_path) and os.path.getsize(arxiv_pdf_path) > 1000:
                    pdf_path = arxiv_pdf_path
                    paper_download._set_pdf_name(server_name or f'{arxiv_id}.pdf')
            if not pdf_path and doi:
                print('Trying direct PDF download...', file=sys.stderr)
                pdf_path = paper_download.fetch_doi_pdf(doi, tmp_dir)
            if not pdf_path and doi:
                # A free copy (OpenAlex) before the shadow: a direct PDF link, else the
                # free page in the browser (publishers like ams.org block scripts)
                free_pdfs, free_page = paper_download.openalex_free(doi)
                for link in free_pdfs:
                    print(f'Trying a free copy{paper_download._known_site(link)}...', file=sys.stderr)
                    pdf_path = paper_download._download_pdf(link, tmp_dir)
                    if pdf_path:
                        break
                # No PDF: the text may be published as a web page (RFCs, reports, open-access HTML).
                # Checked on the free page and the DOI's own landing page before any browser step;
                # a journal article's landing page only counts through an explicit full-text link.
                landing = f'https://doi.org/{doi}'
                pages = [(free_page, True)] if free_page else []
                if not free_page or free_page.lower().rstrip('/') != landing.lower():
                    pages.append((landing, meta.get('type') not in _ARTICLE_TYPES))
                for page, allow_self in pages if not pdf_path else []:
                    print(f'Looking for the full text as a web page{paper_download._known_site(page)}...', file=sys.stderr)
                    web = fulltext_from_page(page, allow_self)
                    if web:
                        print(f'Full text found as a web page: {web["url"]}', file=sys.stderr)
                        content, method, meta['fulltext_url'] = web['content'], 'web', web['source']
                        meta['web_text'] = True
                        break
                if not pdf_path and free_page and not content:
                    pdf_path = paper_download.wait_for_shadow_pdf(doi, meta.get('title', ''), url=free_page, label='the free version')
            if not pdf_path and doi and not content:
                if SHADOW_BASE_URL:
                    pdf_path = paper_download.wait_for_shadow_pdf(doi, meta.get('title', ''))
                else:
                    print('Paper is not publicly accessible and no shadow is configured (set SHADOW_BASE_URL).', file=sys.stderr)
            if not pdf_path and not content:
                print('Could not retrieve PDF.', file=sys.stderr)
                return '', {}, {}
        jobs._processing_slot()   # the paper is here, now wait for a turn to convert it
        if not content and pdf_path:
            content, images_dict, method = converted or pdf_convert.pdf_to_markdown(pdf_path)
            with open(pdf_path, 'rb') as f:
                meta['pdf'] = f.read()   # for --keep-pdf; tmp_dir is gone once this returns
            if content:
                content = paper_md.fix_paper_markdown(content)

    if not content:
        print('Failed to extract paper content.', file=sys.stderr)
        sys.exit(1)

    # Strip leading blank lines and empty blockquotes.
    # For the LaTeX/arXiv path the title lives in pandoc's YAML frontmatter (already
    # stripped); the first H1 is the real first section — do NOT remove it.
    # For the PDF/Datalab path the title appears as a duplicate H1 — strip it.
    lines = content.split('\n')
    while lines and (not lines[0].strip() or re.match(r'^>\s*$', lines[0])):
        lines.pop(0)
    if method != 'arxiv' and lines and re.match(r'^#\s+', lines[0]):
        lines.pop(0)
    while lines and not lines[0].strip():
        lines.pop(0)
    content = '\n'.join(lines).strip()

    # If the LaTeX source provided an abstract (Elsevier frontmatter etc.), prepend it
    abstract_text = meta.get('abstract', '')
    if abstract_text and not re.search(r'#{1,4}\s+\*{0,3}Abstract\*{0,3}\b', content, re.IGNORECASE):
        content = f'## Abstract\n\n{abstract_text}\n\n' + content
    # Normalise abstract heading: "--- Abstract" → "Abstract"
    content = re.sub(r'^(#{1,4})\s*---\s*Abstract', r'\1 Abstract', content,
                     flags=re.MULTILINE | re.IGNORECASE)

    # Fix paper structure: strip pre-title content, remove duplicate titles, move abstract to top
    if method != 'web':   # the PDF repairs (text before the title, duplicate titles…) don't apply to a web page
        fixed = paper_md._fix_paper_structure(content, meta.get('title', ''), meta.get('authors', []), ai_paragraphs=method == 'datalab')
        if len(fixed.split()) < 0.7 * len(content.split()):   # a clean-up never removes most of a paper
            print(f'WARNING: the structure clean-up would drop {len(content.split()) - len(fixed.split())} of '
                  f'{len(content.split())} words — kept the text as converted.', file=sys.stderr)
        else:
            content = fixed
    # Extract keywords from content (removed from body, added as tags below)
    content, paper_keywords = paper_md._extract_paper_keywords(content)

    # Extract abstract text for Gemini context
    abstract_m = re.search(
        r'#{1,4}\s+Abstract\s*\n+(.*?)(?=\n#{1,4}\s|\Z)', content,
        re.DOTALL | re.IGNORECASE
    )
    gemini_context = abstract_m.group(1).strip() if abstract_m else ''
    if len(gemini_context.split()) < MIN_WORDS:   # no abstract, or an empty one: the start of the text
        gemini_context = ' '.join(content.split()[:800])

    title   = notes.clean_heading_text(meta.get('title', ''))
    authors = meta.get('authors', [])
    ai_desc, _, ai_tags, _ = llm.ai_enrich(title, ', '.join(authors[:3]), gemini_context)

    # Replace citation keys with numbers from .bbl (e.g. [GWW] → [4], [Wu11 Thm 1] → [16, Thm 1],
    # [anthony1998mean, larsen2007diffusion] → [3, 24]: every key of a list, not just the first)
    if bbl_key_map:
        _keys_pat = '|'.join(re.escape(k) for k in sorted(bbl_key_map, key=len, reverse=True))
        def _replace_cite(m):
            key, rest = m.group(1), m.group(2) or ''
            num = bbl_key_map.get(key)
            rest = re.sub(r'(,\s*)(' + _keys_pat + r')(?=\s*(?:,|$))',
                          lambda r: f'{r.group(1)}{bbl_key_map[r.group(2)]}', rest)
            return f'[{num}{rest}]' if num else m.group(0)
        content = re.sub(r'\[(' + _keys_pat + r')([\s,][^\]]+)?\]', _replace_cite, content)

    # Build TOC from headings after abstract only, insert before first post-abstract section
    content = notes.link_safe_headings(mdtext.drop_printed_contents(content))
    abstract_end_m = re.search(r'#{1,4}\s+\*{0,3}Abstract\*{0,3}[^\n]*\n', content, re.IGNORECASE)
    toc_source = content[abstract_end_m.end():] if abstract_end_m else content
    toc = notes.build_index(toc_source, min_level=1)
    if toc:
        next_sec = re.search(r'\n(#{1,4}\s+(?!\*{0,3}Abstract\b))', content, re.IGNORECASE)
        if next_sec:
            ins = next_sec.start(1)
            content = content[:ins] + notes._toc_section(toc) + '\n\n' + content[ins:]

    published = meta.get('published', '')
    journal   = meta.get('journal', '')
    doi_str   = meta.get('doi', doi or '')
    words     = len(re.findall(r'\S+', content))

    kw_tags = []
    for kw in paper_keywords:
        kw_slug = vault._slug(kw)
        if kw_slug:
            kw_tags.append(kw_slug)

    author_lines = (['author:'] + [f'  - {notes.yaml_str(a)}' for a in authors]) if authors else []
    fm = notes.build_frontmatter(created, list(ai_tags) + kw_tags, [
        notes.frontmatter_field('title', title),
        f'description: {notes.yaml_str(ai_desc or "[Description to be added]")}',
        notes.frontmatter_url(url, meta.get('fulltext_url')),   # the web page the text came from, if not a PDF
        None if meta.get('web_text') else notes.frontmatter_field('filename', paper_download.PDF_ORIGINAL_NAME),   # the PDF's own file name
        f'doi: {doi_str}' if doi_str else None,
        notes.frontmatter_field('issn', paper_meta.paper_issn(doi_str, meta, content) if doi_str else ''),
        notes.frontmatter_field('isbn', paper_meta.paper_isbn(meta, content)),
        *author_lines,
        notes.frontmatter_field('published', published),
        notes.frontmatter_field('publication', journal),
        f'words: {words}',
        notes.method_field(method),
    ])

    heading = f'# {notes.md_title(title)}' if title else ''
    parts   = [fm] + ([heading] if heading else []) + [content]
    return '\n\n'.join(parts), images_dict, meta


def paper_filename(args, meta):
    """{first author's last name}-{AI filename from the title}, for an RFC after its number
    ({05d}-), unless --filename is given."""
    if args.filename:
        return args.filename
    authors   = meta.get('authors', [])
    last_name = books._author_slug(authors[0]) if authors else ''
    rfc       = re.fullmatch(r'10\.17487/rfc(\d+)', meta.get('doi') or '', re.IGNORECASE)
    ai_name   = vault.generate_filename(meta.get('title', ''), 3 if rfc else None)
    name      = f'{last_name}-{ai_name}' if last_name else ai_name
    return f'{int(rfc.group(1)):05d}-{name}' if rfc else name   # RFCs: 08633-reilly-ntp-best-practices


def doi_link(text):
    """A plain DOI ('10.17487/RFC6298', 'doi:10.17487/RFC6298') as its https://doi.org/ link;
    anything else unchanged."""
    m = re.fullmatch(r'\s*(?:doi:\s*)?(10\.\d{4,9}/\S+?)\s*', text, re.IGNORECASE)
    return f'https://doi.org/{m.group(1)}' if m else text


def route_academia(url, args):
    """Academia.edu: save the page's PDF, or continue with the paper's DOI through the shadow.
    Returns (url to continue with or None when done, the paper's DOI if found)."""
    print('Detected Academia.edu page — extracting PDF URL...', file=sys.stderr)
    pdf_url, academia_doi = paper_meta.extract_academia_pdf_url(url)
    if pdf_url:
        print(f'Found PDF: {pdf_url}', file=sys.stderr)
        note, images_dict, meta = pdf_note.build_pdf(pdf_url, args.project, args.created, skip_doi=True)
        if not note:
            return None, academia_doi
        if notes.read_only(args):
            notes.print_note(note)
            return None, academia_doi
        filename = args.filename or vault.generate_filename(meta.get('title', ''))
        save_dir, filename = notes.save_note(note, args, 'docs', filename, images_dict, source_url=pdf_url)
        if args.keep_pdf:
            pdf_files.save_original_pdf(save_dir, filename, source=pdf_url)
        return None, academia_doi
    if ENABLE_PAPER and academia_doi and SHADOW_BASE_URL:
        print(f'PDF not publicly available — trying shadow for DOI {academia_doi}...', file=sys.stderr)
        # Continue with the paper pipeline
        return SHADOW_BASE_URL.rstrip('/') + '/' + academia_doi, academia_doi
    msg = 'PDF requires login.'
    if academia_doi:
        msg += f' DOI: {academia_doi}'
    msg += ' Download the PDF manually and pass the local file location to defuddle.'
    print(msg, file=sys.stderr)
    return None, academia_doi


def paper_url(url, raw_url):
    """Rewrite paper links (SSRN, arXiv PDF/HTML, publisher and index pages, shadow,
    doi.org variants) to the form the paper pipeline expects. Returns None to stop."""
    if not ENABLE_PAPER:
        return url
    # IETF drafts that became an RFC: the Datatracker redirects /doc/draft-… to /doc/rfcN/
    if (urlparse(raw_url).netloc.lower().endswith('ietf.org')
            and re.search(r'/doc/(?:html/)?draft-', urlparse(raw_url).path)):
        final = http.curl(raw_url, '-o', os.devnull, '-w', '%{url_effective}', text=True).stdout.strip()
        if paper_meta._RFC_PATH.search(urlparse(final).path):
            print(f'Draft became an RFC — using {final}...', file=sys.stderr)
            url = raw_url = final
    # SSRN: derive DOI from abstract_id
    if paper_meta.is_ssrn_url(url):
        ssrn_doi = paper_meta.extract_ssrn_doi(url)
        if not ssrn_doi:
            print('Could not extract abstract_id from SSRN URL.', file=sys.stderr)
            return None
        print(f'Detected SSRN paper — using DOI {ssrn_doi}...', file=sys.stderr)
        url = f'https://doi.org/{ssrn_doi}'

    # arXiv PDF and HTML links: use the abstract page, so the LaTeX source route is tried
    m = re.match(r'https?://(?:www\.)?arxiv\.org/(?:pdf|html)/(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?/?$', raw_url)
    if m:
        url = f'https://arxiv.org/abs/{m.group(1)}'

    # Publisher and paper-index pages (ScienceDirect, Wiley, PubMed, ...): find the DOI
    elif paper_meta.is_paper_site(raw_url):
        pub_doi = paper_meta.paper_site_doi(raw_url)
        if pub_doi:
            print(f'Detected paper page — using DOI {pub_doi}...', file=sys.stderr)
            url = f'https://doi.org/{pub_doi}'
        else:
            print('Paper page detected but no DOI found (the site may block scripts); '
                  'pass the DOI link instead. Reading it as an article...', file=sys.stderr)

    # Normalize shadow URLs to canonical doi.org form
    if paper_meta.is_shadow_url(url):
        doi_part = paper_meta.extract_doi_from_shadow(url)
        if doi_part:
            url = f'https://doi.org/{doi_part}'
        else:
            print('Shadow URL detected but no DOI found in path.', file=sys.stderr)

    # Normalize doi.org URLs to canonical form (strip dx., www., etc.)
    if 'doi.org' in url and 'arxiv.org' not in url:
        doi_part = paper_meta.extract_doi(url)
        if doi_part:
            url = f'https://doi.org/{doi_part}'
    return url


def save_paper(url, args, academia_doi=None, pdf_file=None, converted=None, pdf_source=None):
    """Academic papers (DOI / arXiv / shadow) → papers/. pdf_file and converted reuse a PDF
    and its conversion that the caller already has; pdf_source is where that PDF came from."""
    if notes.read_only(args):
        note, _, _ = build_paper(url, None, args.created, pdf_file=pdf_file, converted=converted)
        if note:
            notes.print_note(note)
        return
    note, images_dict, meta = build_paper(url, args.project, args.created, pdf_file=pdf_file, converted=converted)
    if not note:
        if academia_doi:
            print(f'Paper not found in shadow either. Download the PDF manually and pass the local file location to defuddle. DOI: {academia_doi}', file=sys.stderr)
        return
    note, book = books.as_book(note, args, None if pdf_file is None else pdf_file, meta)
    filename = books.book_filename(args, note) if book else paper_filename(args, meta)
    rfc = re.fullmatch(r'10\.17487/rfc\d+', meta.get('doi') or '', re.IGNORECASE)
    subdir = 'books' if book else 'rfcs' if rfc else 'papers'
    save_dir, filename = notes.save_note(note, args, subdir, filename, images_dict, source_url=pdf_source or url)
    if args.keep_pdf and not meta.get('web_text'):   # a document read from a web page has no PDF
        if pdf_source and not meta.get('pdf'):
            pdf_files.save_original_pdf(save_dir, filename, source=pdf_source)
        else:
            pdf_files.save_original_pdf(save_dir, filename, meta=meta)

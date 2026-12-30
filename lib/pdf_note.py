"""PDF notes."""

import os, re, sys, tempfile
from urllib.parse import urlparse
from lib.config import MIN_WORDS
from lib import (
    books, llm, mdtext, notes, paper_download, paper_meta, paper_note, pdf_convert, pdf_files,
    vault)
from lib.web import checks, handoff, ladder, parse


def build_pdf(url, project, created, skip_doi=False):
    """Download (or copy) a plain PDF and build an Obsidian note."""
    skip_doi = skip_doi or bool(pdf_convert.PAGE_RANGE) or pdf_convert.AS_TYPE == 'doc'   # an excerpt, or --as doc: no paper lookup
    local_path = url if os.path.isabs(url) else None
    with tempfile.TemporaryDirectory() as tmp_dir:
        pdf_name = os.path.basename(url if local_path else urlparse(url).path) or 'document.pdf'
        if not pdf_name.lower().endswith('.pdf'):
            pdf_name += '.pdf'
        pdf_path = os.path.join(tmp_dir, pdf_name)
        if local_path:
            import shutil as _shutil
            _shutil.copy2(local_path, pdf_path)
            paper_download._set_pdf_name(local_path)
        else:
            print('Downloading PDF...', file=sys.stderr)
            paper_download._set_pdf_name(ladder.fetch_pdf(url, pdf_path, 115, archives=True, load=True)[1])
        if not os.path.exists(pdf_path) or os.path.getsize(pdf_path) < 1024:
            print(f'Failed to download PDF or file too small.\n{checks.refused_message(url)}', end='', file=sys.stderr)
            handoff.open_for_user(url)
            return '', {}, {}

        # Scan first ~64KB of raw bytes for embedded ASCII text, then check for DOI
        with open(pdf_path, 'rb') as _f:
            raw = _f.read(65536)
        first_page = b' '.join(re.findall(rb'[\x20-\x7e]{4,}', raw)).decode('ascii', errors='ignore')
        doi = paper_meta.extract_doi_from_pdf_text(first_page)
        pdf_title = paper_meta._pdf_meta_title(pdf_path)
        first_line = paper_meta._pdf_first_line_title(pdf_path)
        if not doi and not skip_doi:
            # Text layer of the first pages (raw bytes are usually compressed), then Crossref
            text = paper_download._pdf_first_pages_text(pdf_path)
            doi = paper_meta.extract_doi_from_pdf_text(text)
            if doi and not paper_meta._title_on_pages((paper_meta.get_paper_metadata(doi) or {}).get('title', ''), text):
                doi = None   # a cited paper's DOI, not this one's
            if not doi:
                doi = paper_meta.crossref_doi_for_pdf(text, paper_meta._pdf_meta_title(pdf_path, raw=True), os.path.basename(url))
                if doi:
                    print(f'Found in Crossref by title: {doi}', file=sys.stderr)
        if doi and not skip_doi:
            print(f'DOI found: {doi} — processing as paper...', file=sys.stderr)
            with open(pdf_path, 'rb') as f:
                return None, None, {'redirect_doi': doi, 'pdf_bytes': f.read()}

        content, images_dict, method = pdf_convert.pdf_to_markdown(pdf_path)
        with open(pdf_path, 'rb') as f:
            pdf_bytes = f.read()             # for --keep-pdf and book detection; tmp_dir goes with this block
        pdf_authors, pdf_published = paper_meta._pdf_meta_people_date(pdf_path, content or '')
        if content and not doi and not skip_doi:
            # Scans without a text layer only become readable now: search Crossref with the converted text
            head = re.search(r'^#{1,2}\s+(.+)$', content, re.M)
            doi = paper_meta.crossref_doi_for_pdf(content[:4000], head.group(1).strip() if head else '', os.path.basename(url))
            if doi:
                print(f'Found in Crossref from the converted text: {doi} — saving as paper...', file=sys.stderr)
                with open(pdf_path, 'rb') as f:
                    return None, None, {'redirect_doi': doi, 'pdf_bytes': f.read(),
                                        'converted': (content, images_dict, method)}

    if not content or len(content.split()) < MIN_WORDS:
        print('PDF conversion produced no usable content.', file=sys.stderr)
        return '', {}, {}

    # Title from the first heading when it opens the document (at most a running header before it; with
    # --pages it is whatever heading comes first, so not the title), else the PDF's title or file name
    title_match = re.search(r'^#{1,2}\s+(.+)$', content, re.MULTILINE)
    if title_match and (pdf_convert.PAGE_RANGE or len(content[:title_match.start()].split()) > 30):
        title_match = None
    if title_match:
        title = title_match.group(1).strip()
        content = content[title_match.end():].lstrip('\n')
        # A cover title set over several lines in different sizes becomes several headings
        # ('Web API Specification for the' / 'OTC Reporting Facility' / 'File Downloads - ORF'):
        # the next heading belongs to it while it ends in a word no title ends with, and so does one
        # right after that continuation in the same size
        level = None
        while True:
            nxt = re.match(r'(#{1,6})\s+(.+)\n*', content)
            dangling = re.search(r'\b(?:the|a|an|of|for|and|or|to|in|on|with|from|by|at)$|[-–&:,]$', title, re.I)
            if not nxt or not (dangling or nxt.group(1) == level):
                break
            level = nxt.group(1)
            title = f'{title} {nxt.group(2).strip()}'
            content = content[nxt.end():]
    else:
        # The first line of the text layer when the conversion dropped it (marker took it for a page header)
        dropped = first_line and vault._slug(first_line) not in vault._slug(' '.join(content.split()[:60]))
        title = pdf_title or (first_line if dropped else '') or re.sub(r'[-_]+', ' ', os.path.splitext(pdf_name)[0]).strip()
    title = notes.clean_heading_text(title)

    words = len(content.split())
    ai_desc, ai_summary, ai_tags, _ = llm.ai_enrich(title, '', content)

    link = pdf_convert.PDF_SOURCE if local_path else url   # where the PDF came from (--source), when known
    if not link:
        site = ''
    else:
        p = urlparse(link)
        root_url = f'{p.scheme}://{p.netloc}'
        site = parse.fetch_defuddle(root_url).get('site', '')
        if not site:
            parts = p.netloc.split('.')
            if len(parts) > 2:
                site = parse.fetch_defuddle(f'{p.scheme}://www.{".".join(parts[-2:])}').get('site', '')

    fm = notes.build_frontmatter(created, ai_tags, [
        notes.frontmatter_field('title', title),
        f'description: {notes.yaml_str(ai_desc or "[Description to be added]")}',
        *([notes.frontmatter_url(link)] if link else []),
        notes.frontmatter_field('filename', paper_download.PDF_ORIGINAL_NAME),   # the PDF's own file name
        notes.frontmatter_field('isbn', paper_meta.paper_isbn({}, content)),          # printed in the document
        notes.frontmatter_field('issn', paper_meta.paper_issn('', {}, content)),
        *(['author:'] + [f'  - {notes.yaml_str(a)}' for a in pdf_authors] if pdf_authors else []),
        notes.frontmatter_field('published', pdf_published),
        notes.frontmatter_field('site', site),
        notes.frontmatter_field('words', words, quote=False),
        notes.method_field(method),
    ])
    summary = ai_summary or '[Summary to be added]'
    content = notes.link_safe_headings(content)
    index = notes.build_index(content)
    index_section = ('\n' + notes._toc_section(index, 'Index') + '\n') if index else '\n---\n'

    note = f"""{fm}

---

# {notes.md_title(title)}

## Summary

{summary}
{index_section}
{content}
"""
    return note, images_dict, {'title': title, 'pdf': pdf_bytes}


def save_pdf(url, args):
    """Plain PDFs (links and local files): scan the first pages for a DOI and continue as a paper
    when there is one, else save the PDF's text to docs/."""
    meta: dict
    if args.doi:   # DOI given: no need to search for it
        doi = re.sub(r'^(https?://(dx\.)?doi\.org/|doi:)', '', args.doi.strip(), flags=re.I)
        note, images_dict, meta = None, None, {'redirect_doi': doi}
        if os.path.isabs(url):
            with open(url, 'rb') as f:
                meta['pdf_bytes'] = f.read()
            paper_download._set_pdf_name(url)
    else:
        note, images_dict, meta = build_pdf(url, args.project, args.created)

    if meta and meta.get('redirect_doi'):
        # First page had a DOI — continue as a paper, reusing the PDF we already have
        pdf_file = None
        if meta.get('pdf_bytes'):
            fd, pdf_file = tempfile.mkstemp(suffix='.pdf')
            with os.fdopen(fd, 'wb') as f:
                f.write(meta['pdf_bytes'])
        try:
            paper_note.save_paper(f'https://doi.org/{meta["redirect_doi"]}', args, pdf_file=pdf_file,
                       converted=meta.get('converted'), pdf_source=args.source or url)
        finally:
            if pdf_file:
                os.remove(pdf_file)
        return
    if not note:
        return
    if notes.read_only(args):
        notes.print_note(note)
        return
    note, book = books.as_book(note, args, None if meta.get('pdf') else url, meta)
    if not book:
        note = mdtext.drop_printed_contents(note)        # a book gets a linked contents table instead
    paper = args.as_type == 'paper'               # --as paper without a DOI: a paper all the same
    filename = books.book_filename(args, note) if book or paper else (args.filename or vault.generate_filename(meta.get('title', '')))
    subdir = 'books' if book else 'papers' if paper else 'docs'
    save_dir, filename = notes.save_note(note, args, subdir, filename, images_dict, source_url=args.source or url)
    if args.keep_pdf:
        if meta and meta.get('pdf'):
            pdf_files.save_original_pdf(save_dir, filename, meta=meta)
        else:
            pdf_files.save_original_pdf(save_dir, filename, source=url)

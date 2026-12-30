"""Books: structure, contents, index and metadata."""

import json, os, re, shutil, subprocess, sys, tempfile, unicodedata
from lib import jobs, llm, notes, paper_meta, pdf_files, vault
from lib.web import http


def _book_norm(text):
    """Comparable form of a heading or contents title: no markup, case or punctuation."""
    text = re.sub(r'\$[^$]*\$|<[^>]+>|[*_`]', ' ', text)
    return re.sub(r'[^a-z0-9]+', ' ', unicodedata.normalize('NFKD', text).lower()).strip()


def book_structure(pdf_path):
    """The book's structure: {'pages', 'outline': [(level, title, pdf page)], 'contents': [entries]}, each
    entry {'kind': part/chapter/section/item, 'num', 'title', 'page'} from the printed table of contents.
    None when the PDF can't be read."""
    if not shutil.which('uv'):
        return None
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c',
                            jobs._BOOK_OUTLINE, pdf_path], capture_output=True, text=True, timeout=300)
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    outline = [tuple(e) for e in info['outline']]
    # The printed contents: the pages of its bookmark, else the first pages that read like one
    first = next((i for i, (_, t, _) in enumerate(outline) if _book_norm(t) in ('contents', 'table of contents')), None)
    if first is not None:
        start = outline[first][2]
        end = next((p for _, _, p in outline[first + 1:] if p > start), start + 1) - 1
    else:
        # No bookmark: the page headed (Table of) Contents and the pages after it that are mostly entries
        start = end = None
        for n in range(1, min(40, info['pages']) + 1):
            page = subprocess.run(['pdftotext', '-f', str(n), '-l', str(n), '-layout', pdf_path, '-'],
                                  capture_output=True, text=True, timeout=60).stdout
            entries = len(re.findall(r'\S\s*\d+\s*$', page, re.M))
            if start is None and re.search(r'(?im)^\s*(?:table of )?contents\s*$', page) and entries >= 5:
                start = end = n
            elif start is not None:
                if entries < 15:
                    break
                end = n
        if start is None or end is None:   # (set together)
            start, end = 1, min(30, info['pages'])
    text = subprocess.run(['pdftotext', '-f', str(start), '-l', str(end), '-layout', pdf_path, '-'],
                          capture_output=True, text=True, timeout=60).stdout
    text = re.split(r'(?im)^\s*list of (?:charts|tables|figures|exhibits|illustrations)\s*$', text)[0]
    contents = _parse_printed_contents(text)
    full = subprocess.run(['pdftotext', '-f', str(end + 1), pdf_path, '-'], capture_output=True, text=True,
                          timeout=300).stdout
    # With the layout kept, a heading whose number sits in a margin column is still one line
    full_layout = subprocess.run(['pdftotext', '-f', str(end + 1), '-layout', pdf_path, '-'],
                                 capture_output=True, text=True, timeout=300).stdout
    for e in contents:                       # the words after the title, to place a lost heading
        if e['kind'] in ('section', 'chapter') and e['num']:
            words = r'\W+'.join(re.findall(r'[^\W_]+', e['title']))        # any hyphen or quote variant
            m = re.search(rf'(?im)^\s*{re.escape(e["num"])}\.?\s+{words}\W*$', full) or \
                re.search(rf'(?im)^\s*{re.escape(e["num"])}\.?\s*\n(?:\s*\d*\s*\n){{0,6}}\s*{words}\W*$', full)
            # (the number can stand on its own line, with the page number before the title)
            if m:
                e['opening'] = ' '.join(full[m.end():m.end() + 600].split()[:30])
            else:
                m = re.search(rf'(?im)^\s*{re.escape(e["num"])}\.?\s+{words}\W*$', full_layout)
                if m:
                    e['opening'] = ' '.join(full_layout[m.end():m.end() + 900].split()[:30])
    first_pages = subprocess.run(['pdftotext', '-l', '12', pdf_path, '-'], capture_output=True, text=True,
                                 timeout=60).stdout
    isbn = re.search(r'ISBN(?:-1[03])?:?\s*(?:97[89][-\s]?)?(?:\d[-\s]?){9}[\dX]\b', first_pages)
    return {'pages': info['pages'], 'outline': outline, 'contents': contents, 'isbn': bool(isbn)}


def _parse_printed_contents(text):
    """Entries of a printed table of contents ('2.3 Bars, 25', '3 Labeling   43', 'PART 1  DATA ANALYSIS  21')."""
    entries, pending = [], ''
    for line in text.splitlines():
        line = line.strip()
        if not line or re.fullmatch(r'[ivxlc]+|\d+|.*\bCONTENTS\b.*|Contents', line, re.I):
            continue
        line = (pending + ' ' + line).strip() if pending else line
        part = re.match(r'^PART\s+([IVX\d]+)\s*:?\s+(\D+?)\s*$', line, re.I)
        if part:                                 # a part without a page number
            entries.append({'kind': 'part', 'num': part.group(1), 'title': part.group(2).strip().title()
                            if part.group(2).isupper() else part.group(2).strip(), 'page': ''})
            pending = ''
            continue
        m = re.match(r'^(.*?)(?:,\s*|\s{2,}|\s+)([ivxlc]+|\d+)$', line, re.I)
        if not m:
            pending = '' if len(line.split()) <= 3 and not pending else line   # a label ('Reference') or a
            continue                                                          # title that continues
        pending = ''
        body, page = m.group(1).strip(), m.group(2)
        part = re.match(r'^PART\s+([IVX\d]+)\s*:?\s+(.+)$', body, re.I)
        num = re.match(r'^((?:\d+|[A-Z])(?:\.(?:\d+|[A-Z]))+)\.?\s+(.+)$', body)
        chapter = re.match(r'^(?:Chapter\s+)?(\d+)\.?\s+(.+)$', body, re.I)
        appendix = re.match(r'^Appendix\s+([A-Z])\.?:?\s+(.+)$', body)
        if appendix:
            entries.append({'kind': 'chapter', 'num': appendix.group(1), 'title': appendix.group(2).strip(),
                            'page': page, 'appendix': True})
        elif part:
            entries.append({'kind': 'part', 'num': part.group(1), 'title': part.group(2).strip().title(), 'page': page})
        elif num:
            entries.append({'kind': 'section', 'num': num.group(1), 'title': num.group(2).strip(), 'page': page})
        elif chapter:
            entries.append({'kind': 'chapter', 'num': chapter.group(1), 'title': chapter.group(2).strip(), 'page': page})
        else:
            entries.append({'kind': 'item', 'num': '', 'title': body.title() if body.isupper() else body, 'page': page})
    return entries


def is_book(structure):
    """A book: 50+ pages with an ISBN on its first pages (a single chapter or proceedings paper carries
    its book's ISBN too, hence the length), or 100+ pages with at least three chapters."""
    if not structure:
        return False
    if structure['pages'] >= 50 and structure.get('isbn'):
        return True
    if structure['pages'] < 100:
        return False
    chapters = [e for e in structure['contents'] if e['kind'] == 'chapter']
    numbered = [t for _, t, _ in structure['outline'] if re.match(r'^(?:Chapter\s+)?\d+\b', t, re.I)]
    return len(chapters) >= 3 or len(numbered) >= 3


_BOOK_CAPTION = re.compile(r'^(?:snippet|listing|code|example|exhibit|algorithm|box|figure|table)\s+[\dA-Z]+(?:\.\d+)*\b', re.I)
_BOOK_ITEMS = ('exercises', 'references', 'bibliography', 'notes', 'further reading', 'summary', 'problems')


def fix_book_markdown(md, structure, title=''):
    """Give a converted book consistent structure: Part #, chapter ##, section ### and deeper by numbering,
    titles as printed in the contents; code listings, examples and exercises as text instead of headings;
    empty headings removed; the printed contents replaced by a linked table (see book_contents_table)."""
    contents = structure['contents']
    sections = {e['num']: e for e in contents if e['kind'] == 'section'}
    chapters = {_book_norm(e['title']): e for e in contents if e['kind'] == 'chapter'}
    parts = {_book_norm(e['title']): e for e in contents if e['kind'] == 'part'}
    items = {_book_norm(e['title']) for e in contents if e['kind'] == 'item'}
    out, fence, chapter, level, in_exercises, skipping = [], False, None, 1, False, False
    seen_chapter, passed, skipped = False, set(), []
    entry_key = lambda t: _book_norm(re.sub(r'^(?:part\s+[ivx\d]+\s*:?|chapter\s+\d+\s*[.:]?|appendix\s+[A-Z]\s*[.:]?|'
                                            r'\d+\.?)\s+', '', t, flags=re.I))
    after_contents = entry_key(contents[0]['title']) if contents else ''   # first entry after the contents
    # Before the printed contents (title pages, preface) nothing is a part, chapter or section yet
    body_started = not re.search(r'(?im)^#{1,6}\s*[*_]*(?:table of )?contents[*_]*\s*$', md)
    for line in md.split('\n'):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        h = None if fence else re.match(r'^(#{1,6})\s*(.*)$', line)
        if not fence and not h and not skipping:     # a section title marker kept as plain or bold text
            lost = re.fullmatch(r'\**\s*(\d+(?:\.(?:\d+|[A-Z]))+)\.?\s+(.+?)\s*\**', line.strip())
            if lost and lost.group(1) in sections and lost.group(1) not in passed \
                    and _book_norm(lost.group(2)) == _book_norm(sections[lost.group(1)]['title']):
                h = re.match(r'^(#)\s*(.*)$', '# ' + lost.group(1) + ' ' + lost.group(2))
        if skipping:                              # the printed contents: up to its first entry's own heading
            if not h or entry_key(notes.clean_heading_text(re.sub(r'[*_]+', '', h.group(2)))) != after_contents:
                skipped.append(line)
                continue
            skipping, skipped, body_started = False, [], True
        if not h:
            out.append(line)
            continue
        # Without emphasis markers (outside formulas): '### ***Why ...?***', '1.3.2.5 *Meta-Strategies*'
        text = notes.clean_heading_text(re.sub(r'(\$[^$]*\$)|[*_]+(?=\S)|(?<=\S)[*_]+', lambda x: x.group(1) or '',
                                         h.group(2).strip()))
        key = _book_norm(re.sub(r'^(?:part\s+[ivx\d]+\s*:?|chapter\s+\d+\s*[.:]?|appendix\s+[A-Z]\s*[.:]?|\d+\.?)\s+',
                                '', text, flags=re.I))
        if not _book_norm(text):
            continue                              # empty or '_____'
        if _book_norm(text) in ('contents', 'table of contents') and not seen_chapter:
            out += ['# Contents', '', '<!-- book contents -->']
            skipping = True
            continue
        if not body_started:                      # title pages and preface: headings as they are
            out.append(f'# {text}')
            continue
        if title and _book_norm(text) == _book_norm(title) and not seen_chapter:
            continue                              # the title page repeats the note's title
        if key in parts:
            e = parts[key]
            out.append(f'# Part {e["num"]}: {e["title"]}')
            level, in_exercises = 1, False
        elif key in chapters and not re.match(r'^\d+\.\d', text):
            e = chapters[key]
            chapter, seen_chapter = e['num'], True
            out.append(f'## Appendix {e["num"]}: {e["title"]}' if e.get('appendix') else f'## {e["num"]} {e["title"]}')
            level, in_exercises = 2, False
        elif m := re.match(r'^(\d+(?:\.(?:\d+|[A-Z]))+)\.?\s', text):
            num = m.group(1)
            if in_exercises and (num not in sections or num in passed):   # exercise 2.1, not section 2.1
                out.append(f'**{num}** {text[len(num):].strip()}')
                continue
            passed.add(num)
            e = sections.get(num)
            depth = min(num.count('.') + 2, 6)
            out.append(f'{"#" * depth} {num} {e["title"] if e else text[len(num):].strip()}')
            level, in_exercises = depth, False
        elif _BOOK_CAPTION.match(text):
            out.append(f'**{text}**')
        elif _book_norm(text) in _BOOK_ITEMS:
            depth = 3 if chapter else 1
            out.append(f'{"#" * depth} {text.title() if text.isupper() else text}')
            level, in_exercises = depth, _book_norm(text) in ('exercises', 'problems')
        elif key in items or not seen_chapter:
            out.append(f'# {text.title() if text.isupper() else text}')   # front and back matter
            level, in_exercises = 1, False
        else:
            out.append(f'{"#" * min(level + 1, 6)} {text}')   # e.g. FAQ questions under their section
    if skipping:                                  # the contents' end was never found: keep everything
        out += skipped
    md, restored = restore_book_headings('\n'.join(out), structure)
    if restored:
        print(f'Restored {restored} section heading{"s" if restored > 1 else ""} the conversion lost', file=sys.stderr)
    return md.replace('<!-- book contents -->', book_contents_table(structure, md))


def restore_book_headings(md, structure):
    """Put back section headings the converter lost: before the paragraph that opens the section in the
    PDF, searched in order after the previous section's heading. Returns (md, number restored)."""
    lines, restored, pos = md.split('\n'), 0, 0
    heads = {_book_norm(t) for t in re.findall(r'^#{1,6} (.+)$', md, re.M)}
    for e in structure['contents']:
        if e['kind'] not in ('section', 'chapter') or not e['num']:
            continue
        head = f'{e["num"]} {e["title"]}'
        found = next((i for i in range(pos, len(lines)) if re.match(r'#{1,6} ', lines[i])
                      and _book_norm(lines[i].lstrip('#')) == _book_norm(head)), None)
        if found is not None:
            pos = found + 1
            continue
        if _book_norm(head) in heads or not e.get('opening'):
            continue
        # The opening's run of longer words: formulas, short words and punctuation differ in the note
        long = lambda t: ' '.join(w for w in _book_norm(t).split() if len(w) > 3)
        key = ' '.join(long(e['opening']).split()[:5])
        at = next((i for i in range(pos, len(lines)) if len(key.split()) >= 4 and not lines[i].startswith('#')
                   and key in long(lines[i])), None)
        if at is None:
            continue
        depth = 2 if e['kind'] == 'chapter' else min(e['num'].count('.') + 2, 6)
        lines[at:at] = [f'{"#" * depth} {head}', '']
        pos, restored = at + 2, restored + 1
    return '\n'.join(lines), restored


def book_contents_table(structure, md):
    """The printed contents as one table, each entry linked to its heading when the note has it."""
    prose = re.sub(r'^(```|~~~).*?^\1[^\n]*$', '', md, flags=re.M | re.S)     # headings outside code
    order = [(len(h), t) for h, t in re.findall(r'^(#{1,6}) (.+)$', prose, re.M)]
    heads = {}
    for _, t in order:
        heads.setdefault(_book_norm(t), t)

    def in_chapter(chapter, title):
        """The chapter's own heading for title (e.g. its Exercises), or None."""
        start = next((i for i, (_, t) in enumerate(order) if t == chapter), None)
        if start is None:
            return None
        for lvl, t in order[start + 1:]:
            if lvl <= order[start][0]:
                return None                       # next chapter or part
            if _book_norm(t) == _book_norm(title):
                return t
        return None

    rows, chapter_head = ['| Section | Title | Page |', '|---|---|---|'], ''
    for e in structure['contents']:
        label = {'part': f'Part {e["num"]}', 'chapter': f'Appendix {e["num"]}' if e.get('appendix') else e['num'],
                 'section': e['num']}.get(e['kind'], '')
        full = f'{label}: {e["title"]}' if e['kind'] == 'part' or e.get('appendix') else \
            (f'{label} {e["title"]}' if label else e['title'])
        target = heads.get(_book_norm(full))
        if e['kind'] == 'chapter':
            chapter_head = target or ''           # a missing chapter heading: no links into the previous one
        own = in_chapter(chapter_head, e['title']) if e['kind'] == 'item' and chapter_head else None
        if own:
            link = f'[[#{chapter_head}#{own}\\|{e["title"]}]]'          # the chapter's own Exercises
        else:
            link = f'[[#{target}\\|{label or e["title"]}]]' if target else (label or e['title'])
        title_cell = e['title'] if label else ''
        rows.append(f'| {link if label else ""} | {title_cell or link} | {e["page"]} |')
    return '\n'.join(rows)


_ISBN13 = '''
import sys, json, isbnlib
out = []
for raw in sys.argv[1:]:
    c = isbnlib.canonical(raw)
    c = isbnlib.to_isbn13(c) if isbnlib.is_isbn10(c) else c
    if isbnlib.is_isbn13(c) and c not in [x[0] for x in out]:
        out.append([c, isbnlib.mask(c) or c])
print(json.dumps(out))
'''


def isbn13s(candidates):
    """Valid ISBNs among candidates as [(digits, hyphenated)], ISBN-10s converted to ISBN-13 (the standard
    since 2007). Hyphens follow the International ISBN Agency's ranges (isbnlib via uv); without uv the
    plain digits of the 13-digit candidates."""
    if not candidates:
        return []
    if shutil.which('uv'):
        try:
            r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'isbnlib', 'python', '-c', _ISBN13,
                                *candidates], capture_output=True, text=True, timeout=120)
            return [tuple(x) for x in json.loads(r.stdout.strip().splitlines()[-1])]
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
    digits = [re.sub(r'[^\dX]', '', c.upper()) for c in candidates]
    return [(d, d) for d in dict.fromkeys(digits) if len(d) == 13]


# An ISBN as printed: 'ISBN 978-1-107-09114-6 (Hardback)', 'ISBN-13: 9780…', 'ISBN 0-521-…', with en
# dashes, and OCR's letters for digits (978 l l 07091146); a bare 978/979 number counts too
_ISBN_LABELLED = re.compile(r'\bI\s?S\s?B\s?N(?:[-\s]?1[03])?\s*(?:\([^)\n]{0,30}\)\s*)?[:\uff1a]?\s*'
                            r'((?:[\dlIOo][-\u2010-\u2015\s]?){9,16}[\dXxlIOo])', re.I)
_ISBN_BARE = re.compile(r'\b97[89](?:[-\u2010-\u2015\s]?[\dlIO]){10}\b')


def _isbn_candidates(text):
    """ISBN candidates printed in text, OCR's letters read as digits; isbn13s() keeps the valid ones."""
    found = _ISBN_LABELLED.findall(text) + _ISBN_BARE.findall(text)
    return [c.translate(str.maketrans('lIOo', '1100')) for c in found]


def _loc_lookup(isbn):
    """Title, authors, publisher and year for an ISBN from the Library of Congress catalogue (SRU,
    MODS records; loc.gov's JSON API turns scripts away); {} when it has no record."""
    import xml.etree.ElementTree as ET
    try:
        r = http.curl(f'http://lx2.loc.gov:210/lcdb?version=1.1&operation=searchRetrieve&query=bath.isbn={isbn}'
                 '&maximumRecords=1&recordSchema=mods', max_time=20)
        mods = ET.fromstring(r.stdout).find('.//{http://www.loc.gov/mods/v3}mods')
    except (OSError, subprocess.SubprocessError, ET.ParseError):
        return {}
    if mods is None:
        return {}
    ns = {'m': 'http://www.loc.gov/mods/v3'}
    def name(text):   # 'Cartea, Álvaro.' / 'Smith, John, 1950-' -> 'Álvaro Cartea' / 'John Smith'
        parts = [p.strip(' .') for p in unicodedata.normalize('NFC', text).split(',')]
        parts = [p for p in parts if p and not re.fullmatch(r'[\d\s-]+', p)]
        return paper_meta._clean_author(' '.join(parts[1:2] + parts[:1]) if len(parts) > 1 else (parts[0] if parts else ''))
    authors = []
    for n in mods.findall('m:name[@type="personal"]', ns):
        roles = [t.text or '' for t in n.findall('.//m:roleTerm', ns)]
        roles = [r.strip(' .,') for r in roles if r.strip(' .,')]   # co-authors often carry no role
        if n.get('usage') == 'primary' or not roles or any(re.match(r'(?:author|editor|creator)', r, re.I) for r in roles):
            authors.append(name(' '.join(t.text or '' for t in n.findall('m:namePart', ns) if not t.get('type'))))
    publisher = next((a.findtext('m:namePart', '', ns) for a in mods.findall('.//m:originInfo/m:agent', ns)
                      if 'publisher' in ' '.join(t.text or '' for t in a.findall('.//m:roleTerm', ns))), '') \
        or mods.findtext('.//m:originInfo/m:publisher', '', ns)
    year = re.search(r'\d{4}', ' '.join(d.text or '' for d in mods.findall('.//m:originInfo/m:dateIssued', ns)))
    return {'title': (mods.findtext('m:titleInfo/m:title', '', ns) or '').strip(' /:'), 'authors': [a for a in authors if a],
            'publisher': publisher.strip(' ,:;'), 'published': year.group(0) if year else ''}


def _isbn_lookup(isbn):
    """Title, authors, publisher and year for an ISBN-13, combined from Open Library, the Library of
    Congress and Google Books: the authors from the source that lists the most (LOC keeps only the
    main author as a name), every other field from the first that has it; {} when none knows it."""
    found = []
    try:
        data = json.loads(http.curl(f'https://openlibrary.org/api/books?bibkeys=ISBN:{isbn}&format=json&jscmd=data',
                               max_time=15).stdout or b'{}').get(f'ISBN:{isbn}')
    except (OSError, subprocess.SubprocessError, ValueError):
        data = None
    if data:
        year = re.search(r'\d{4}', data.get('publish_date', ''))
        found.append({'title': data.get('title', ''), 'authors': [a['name'] for a in data.get('authors', [])],
                      'publisher': (data.get('publishers') or [{}])[0].get('name', ''),
                      'published': year.group(0) if year else ''})
    found.append(_loc_lookup(isbn))
    try:
        items = json.loads(http.curl(f'https://www.googleapis.com/books/v1/volumes?q=isbn:{isbn}',
                                max_time=15).stdout or b'{}').get('items') or []
    except (OSError, subprocess.SubprocessError, ValueError):
        items = []
    if items:
        v = items[0].get('volumeInfo') or {}
        found.append({'title': v.get('title', ''), 'authors': v.get('authors') or [], 'publisher': v.get('publisher', ''),
                      'published': (v.get('publishedDate') or '')[:10]})
    found = [f for f in found if f]
    if not found:
        return {}
    first = lambda k: next((f[k] for f in found if f.get(k)), '')
    return {'title': first('title'), 'authors': max((f.get('authors') or [] for f in found), key=len),
            'publisher': first('publisher'), 'published': first('published')}


def book_metadata(pdf_path):
    """Author(s), publisher, publication date and ISBN-13 of a book: the ISBN printed on its first pages
    (any form, OCR slips repaired), looked up in Open Library, the Library of Congress or Google Books;
    what is still missing is
    read from the title and copyright pages by the AI model, and kept only when the PDF shows it (a
    name's last name, the year). {} when nothing is found."""
    text = subprocess.run(['pdftotext', '-l', '12', pdf_path, '-'], capture_output=True, text=True,
                          timeout=60).stdout
    meta, isbns = {}, isbn13s(_isbn_candidates(text))
    for isbn, hyphenated in isbns:
        if found := _isbn_lookup(isbn):
            meta = {**found, 'isbn': hyphenated}
            break
    if isbns and not meta:
        meta = {'isbn': isbns[0][1]}      # a valid ISBN no catalogue knows: still the book's number
    if not (meta.get('authors') and meta.get('publisher') and meta.get('published')) and text.strip():
        pages = re.sub(r'[ \t]+', ' ', text)[:15000]
        ai = llm.ai_json(f"""These are the first pages of a book (title page, copyright page). Return ONLY a JSON object:
{{"authors": ["First Last", ...], "publisher": "...", "published": "YYYY or YYYY-MM-DD", "isbn": "..."}}
Rules:
- authors: the people named as authors (or editors) on the title page, as "First Last"; an organisation only when no person is named
- published: the publication date of this edition as printed (copyright year or "first published"), not a reprint year
- isbn: the ISBN of this edition when printed, else ""
- use "" or [] for anything the pages do not show; never guess

{pages}""", timeout=90)
        seen = text.lower()
        authors = [a for a in ai.get('authors') or [] if isinstance(a, str) and a.split()
                   and a.split()[-1].lower().strip('.,') in seen]
        published = str(ai.get('published') or '')
        published = published if re.fullmatch(r'\d{4}(-\d{2}(-\d{2})?)?', published) and published[:4] in text else ''
        publisher = str(ai.get('publisher') or '')
        if not meta.get('authors'):
            meta['authors'] = authors
        if not meta.get('published'):
            meta['published'] = published
        if not meta.get('publisher') and publisher and publisher.split()[0].lower() in seen:
            meta['publisher'] = publisher
        if not meta.get('isbn') and (more := isbn13s(_isbn_candidates(f"ISBN {ai.get('isbn') or ''}"))):
            meta['isbn'] = more[0][1]
    if not any(meta.get(k) for k in ('authors', 'publisher', 'published', 'isbn')):
        return {}
    return {'title': meta.get('title', ''), 'authors': meta.get('authors') or [], 'publisher': meta.get('publisher', ''),
            'published': meta.get('published', ''), 'isbn': meta.get('isbn', '')}


def book_index(pdf_path, structure):
    """The book's back-of-book index as a nested Markdown list, read from the PDF's text layer: each page
    split into its columns, main entries at the column edge, sub-entries indented, wrapped lines indented
    further, '(Continued)' column heads joined to their entry. None when there is no recognisable index."""
    pages = structure['pages']
    start = next((p for _, t, p in structure['outline'] if _book_norm(t) in ('index', 'subject index')), None)
    texts = {}
    if start is None:                            # no bookmark: a page near the end headed 'Index'
        for n in range(max(1, pages - 40), pages + 1):
            texts[n] = subprocess.run(['pdftotext', '-f', str(n), '-l', str(n), '-layout', pdf_path, '-'],
                                      capture_output=True, text=True, timeout=60).stdout
            if re.match(r'\s*(?:subject\s+)?index\s*$', next((l for l in texts[n].split('\n') if l.strip()), ''), re.I):
                start = n
                break
    if start is None:
        return None
    entries = []                                  # [level, text]
    for n in range(start, pages + 1):
        text = texts.get(n) or subprocess.run(['pdftotext', '-f', str(n), '-l', str(n), '-layout', pdf_path, '-'],
                                              capture_output=True, text=True, timeout=60).stdout
        lines = [l.rstrip() for l in text.split('\n')]
        lines = [l for l in lines if l.strip() and not re.fullmatch(r'\s*(?:\d+\s+)?(?:subject\s+)?index(?:\s+\d+)?\s*', l, re.I)
                 and not re.match(r'\s*page numbers (?:followed|in)', l, re.I)]
        # where the second column starts: the leftmost position, past the middle, at which text follows a gap
        starts = [m.end() for l in lines for m in re.finditer(r'\S {2,}(?=\S)', l) if m.end() > 25]
        split = min((p for p in set(starts) if starts.count(p) >= 3), default=None)
        columns = [[l[:split].rstrip() for l in lines], [l[split:].rstrip() for l in lines]] if split else [lines]
        for col in columns:
            col = [l for l in col if l.strip()]
            if not col:
                continue
            base = min(len(l) - len(l.lstrip()) for l in col)
            for l in col:
                rel, t = len(l) - len(l.lstrip()) - base, l.strip()
                cont = re.match(r'(.+?)\s*\((?:continued|cont\.?)\)$', t, re.I)
                if cont:                          # 'Backtesting (Continued)': its sub-entries follow
                    if not entries or _book_norm(entries[-1][1]) != _book_norm(cont.group(1)):
                        mains = [e for e in entries if e[0] == 0]
                        if not mains or not _book_norm(mains[-1][1]).startswith(_book_norm(cont.group(1))):
                            entries.append([0, cont.group(1)])
                    continue
                if rel >= 4 and entries:          # a wrapped line
                    prev = entries[-1][1]
                    entries[-1][1] = prev[:-1] + t if prev.endswith('-') and t[:1].islower() else f'{prev} {t}'
                elif rel >= 1 and entries:
                    entries.append([1, t])
                else:
                    entries.append([0, t])
    # A '(Continued)' that wrapped onto the next line: drop the repeated entry, its sub-entries then
    # follow the original one
    kept, last_main = [], ''
    for lvl, t in entries:
        cont = re.match(r'(.+?)\s*\((?:continued|cont\.?)\)$', t, re.I)
        if cont and lvl == 0 and _book_norm(cont.group(1)) == _book_norm(last_main):
            continue
        if cont:
            t = cont.group(1)
        if lvl == 0:
            last_main = t
        kept.append((lvl, t))
    if len(kept) < 30:
        return None
    return '\n'.join(('  - ' if lvl else '- ') + re.sub(r'\s{2,}', ' ', t) for lvl, t in kept)


def bookify_note(note, pdf_path, structure=None):
    """Turn a note built from a book PDF into a book note: structure fixed by fix_book_markdown, the
    Index callout rebuilt from it, and author/publisher/year from the ISBN. Returns (note, structure)."""
    structure = structure or book_structure(pdf_path)
    if not structure:
        return note, None
    # frontmatter | title, summary (and the old Index callout) | divider | body
    fm_end = note.find('\n---\n', 4) + 5
    summary = re.search(r'^## Summary\n', note[fm_end:], re.M)
    if fm_end < 5 or not summary:
        return note, structure
    div = note.find('\n---\n', fm_end + summary.end())
    if div < 0:
        return note, structure
    fm, top, sep, body = note[:fm_end], note[fm_end:div], '\n---\n', note[div + 5:]
    top = re.sub(r'\n> \[!note\]-? (?:Index|Contents)\n(?:>.*\n?)*', '\n', top)
    title = re.search(r'^title: "(.*)"$', fm, re.M)
    body = fix_book_markdown(body, structure, title.group(1) if title else '')
    # The back-of-book index, rebuilt from the PDF: converters lose its columns and indentation
    index_list = book_index(pdf_path, structure)
    heads = list(re.finditer(r'^(#{1,6}) (?:subject )?index\s*$', body, re.M | re.I))
    if index_list and heads:
        h = heads[-1]
        end = re.search(rf'^#{{1,{len(h.group(1))}}} ', body[h.end():], re.M)
        end = h.end() + end.start() if end else len(body)
        note_line = re.search(r'^\*?page numbers (?:followed|in).*$', body[h.end():end], re.M | re.I)
        body = (body[:h.end()] + '\n\n' + (note_line.group(0) + '\n\n' if note_line else '') + index_list + '\n'
                + ('\n' + body[end:] if end < len(body) else ''))
    index = notes.build_index(body, min_level=1)
    callout = ('\n' + notes._toc_section(index, 'Index').rsplit('\n\n---', 1)[0] + '\n') if index else ''
    meta = book_metadata(pdf_path)
    if meta:
        extra = ['author:\n' + '\n'.join(f'  - {notes.yaml_str(a)}' for a in meta['authors'])] if meta['authors'] and 'author:' not in fm else []
        extra += [notes.frontmatter_field('published', meta['published'])] if meta['published'] and 'published:' not in fm else []
        extra += [notes.frontmatter_field('publication', meta['publisher'])] if meta['publisher'] and 'publication:' not in fm else []
        extra += [f'isbn: "{meta["isbn"]}"'] if meta['isbn'] and 'isbn:' not in fm else []
        if extra:
            fm = re.sub(r'(\ndescription: .*\n)', lambda x: x.group(1) + '\n'.join(e for e in extra if e) + '\n', fm, count=1)
    return fm + top.rstrip('\n') + '\n' + callout + sep + body, structure


def as_book(note, args, source=None, meta=None):
    """(note, True) as a book note (bookify_note) with --as book, or when the PDF is a book (is_book);
    (note, False) otherwise and with --as doc/paper. source/meta: where the PDF is, as for save_original_pdf."""
    if args.as_type in ('doc', 'paper'):
        return note, False
    if not args.book and source is None and not (meta or {}).get('pdf'):
        return note, False                     # e.g. an arXiv paper converted from its LaTeX source
    data = pdf_files.original_pdf_bytes(source, meta)
    if not data:
        return note, False
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'book.pdf')
        with open(path, 'wb') as f:
            f.write(data)
        if not args.book:
            pages = re.search(r'^Pages:\s+(\d+)', subprocess.run(['pdfinfo', path], capture_output=True,
                                                               text=True).stdout, re.M)
            if not pages or int(pages.group(1)) < 50:
                return note, False
        structure = book_structure(path)
        if not (args.book or is_book(structure)):
            return note, False
        print('Book: fixing its structure from the bookmarks and printed contents...', file=sys.stderr)
        return bookify_note(note, path, structure)[0], True


# Words that mark an organisation, in English, Dutch, German, French, Spanish, Portuguese and Italian
_ORGANISATION = re.compile(
    r'\b(?:Company|Co|Corp(?:oration)?|Inc|Ltd|LLC|plc|GmbH|AG|SA|S\.A|SpA|NV|BV|Bank|Banco|Banca|Banque|Trust|'
    r'Group|Grupo|Gruppo|Groupe|Gruppe|Groep|Universit\w*|Universidad\w*|Universiteit|Institut\w*|Istituto|'
    r'Association|Asociaci\w+|Associa\w+|Vereniging|Verein|Verband|Society|Soci[eé]t[eé]|Sociedad|Societ[aà]|'
    r'Gesellschaft|Council|Conseil|Consejo|Consiglio|Raad|Committee|Comit[eé]|Agency|Agence|Agencia|Agenzia|Agentur|'
    r'Foundation|Fundaci[oó]n|Funda[cç][aã]o|Fondazione|Fondation|Stiftung|Stichting|Organi[sz]a\w+|Office|Oficina|'
    r'Bureau|Department|Departamento|Ministry|Minist\w+|Board|Commission|Comisi[oó]n|Commissione|Kommission|Commissie|'
    r'Press|Verlag|Editorial|[EÉ]ditions|Editora|Editore|Uitgeverij)\b\.?', re.I)


# Articles (skipped before an organisation's first word) and the small words between its main words
# ('Bank for International Settlements' -> bank-international), after _slug(): für -> fur, à -> a.
# English, Dutch, German, French, Spanish, Portuguese, Italian
_ARTICLES = {'the', 'a', 'an', 'de', 'het', 'een', 'der', 'die', 'das', 'ein', 'eine', 'le', 'la', 'les', 'l', 'un',
             'une', 'el', 'los', 'las', 'una', 'o', 'os', 'as', 'um', 'uma', 'il', 'lo', 'gli', 'i', 'uno'}
_LINK_WORDS = _ARTICLES | {
    'of', 'for', 'and', 'on', 'in', 'with', 'to', 'at', 'by', 'from', 'into', 'upon', 'or',
    'van', 'voor', 'en', 'met', 'te', 'op', 'bij', 'aan', 'uit',
    'und', 'fur', 'mit', 'zu', 'zur', 'zum', 'von', 'vom', 'im', 'am', 'aus', 'bei',
    'du', 'des', 'et', 'pour', 'sur', 'au', 'aux', 'avec', 'dans', 'par',
    'del', 'y', 'e', 'con', 'para', 'por', 'al',
    'do', 'da', 'dos', 'das', 'com', 'em', 'no', 'na', 'nos', 'nas',
    'di', 'della', 'dello', 'dei', 'delle', 'degli', 'per', 'nel', 'nella'}


def _author_slug(name):
    """The file-name part for an author: a person's last name, an organisation's first word after any
    article, and the next meaningful one too when that word is short or only names the kind of
    organisation ('Morgan Guaranty Trust Company' -> morgan, 'The MIT Press' -> mit-press,
    'Banco de España' -> banco-espana)."""
    words = name.split()
    if not words:
        return ''
    if not _ORGANISATION.search(name):
        return vault._slug(words[-1])
    words = [w for w in (vault._slug(w) for w in words) if w]
    while len(words) > 1 and words[0] in _ARTICLES:
        words.pop(0)
    second = next((w for w in words[1:] if w not in _LINK_WORDS), '')
    # a short first word, or one that only says what kind of organisation it is (Banco de España)
    generic = _ORGANISATION.fullmatch(words[0])
    return f'{words[0]}-{second}' if second and (len(words[0]) < 5 or generic) else words[0]


def book_filename(args, note):
    """{first author's last name}-{AI filename from the title} for a book (or a paper without a DOI),
    unless --filename is given."""
    if args.filename:
        return args.filename
    title = re.search(r'^title: "(.*)"$', note, re.M)
    author = re.search(r'^author:\n  - "(.*)"$', note, re.M)
    ai_name = vault.generate_filename(title.group(1) if title else '')
    last = _author_slug(author.group(1)) if author else ''
    return f'{last}-{ai_name}' if last else ai_name

"""Cleaning PDF Markdown: code, tables, lists, headings, equations."""

import difflib, json, os, re, shutil, subprocess, sys, tempfile, unicodedata
from lib import llm, notes, pdf_convert, vault


def missing_pages(pdf_path, md, min_run=5):
    """Runs of at least min_run consecutive PDF pages whose text is nowhere in the note (e.g. a conversion
    that stopped partway): a page counts as missing when under 10% of its 4-word runs are in the note.
    Returns [(first, last)] (1-based); pages without a text layer don't count as missing."""
    # Both sides as their words of 4+ letters: formulas and short words differ most between PDF and note
    words_of = lambda t: [w for w in re.sub(r'[^a-z]+', ' ', unicodedata.normalize('NFKD', t).lower()).split()
                          if len(w) > 3]
    note = ' ' + ' '.join(words_of(md)) + ' '
    pages = subprocess.run(['pdftotext', pdf_path, '-'], capture_output=True, text=True, timeout=300).stdout.split('\f')
    runs, start = [], None
    for i, text in enumerate(pages, 1):
        words = words_of(text)
        if len(words) < 40:                     # blank, scanned, formula or nearly empty page: no evidence
            missing = start is not None
        else:                                   # a page that made it in has many of its 4-word runs in the
            chunks = [' '.join(words[j:j + 4]) for j in range(0, len(words) - 4, 4)]   # note, a lost one ~none
            missing = sum(f' {c} ' in note for c in chunks) < 0.1 * len(chunks)
        if missing and start is None:
            start = i
        elif not missing and start is not None:
            if i - start >= min_run:
                runs.append((start, i - 1))
            start = None
    if start is not None and len(pages) - start + 1 >= min_run:
        runs.append((start, len(pages)))
    return runs


_QUOTE_DEBRIS = re.compile(r"^\s*['’‘\"]{1,3}(?:\s+['’‘\"]{1,3})?\s*,?\s*$")


_CONFUSABLE = str.maketrans({'l': '1', 'I': '1', '|': '1', 'O': '0', 'o': '0', '’': "'", '‘': "'", '“': '"', '”': '"'})
_STRAIGHT_QUOTES = str.maketrans({'’': "'", '‘': "'", '“': '"', '”': '"'})   # code never has typeset quotes


def correct_code_from_pdf(md, pdf_path):
    """Code lines that OCR misread (applyPtS1OnT1 for applyPtSlOnT1: l/1/I, O/0, curly quotes) replaced by
    the PDF text layer's characters, when the two differ only in such look-alike characters; other code
    is left alone. Spacing and indentation stay the note's. Returns (md, number of lines corrected)."""
    if '```' not in md:
        return md, 0
    layout = subprocess.run(['pdftotext', '-layout', pdf_path, '-'], capture_output=True, text=True,
                            timeout=300).stdout
    squash = lambda l: re.sub(r'\s+', '', l)
    exact = {squash(l) for l in layout.split('\n')}
    lookalike = {}
    for l in layout.split('\n'):
        if len(l.strip()) >= 8:
            lookalike.setdefault(squash(l).translate(_CONFUSABLE), l.strip())
    out, fence, fixed = [], False, 0
    for line in md.split('\n'):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        elif fence and len(line.strip()) >= 8 and squash(line) not in exact:
            pdf_line = lookalike.get(squash(line).translate(_CONFUSABLE))
            good = squash(pdf_line or '').translate(_STRAIGHT_QUOTES)
            if pdf_line and good != squash(line):
                # Swap only the look-alike characters; the note's spacing stays (the PDF's can be off)
                chars, good = list(line), iter(good)
                for n, ch in enumerate(chars):
                    if not ch.isspace():
                        chars[n] = next(good)
                line = ''.join(chars)
                fixed += 1
        out.append(line)
    return '\n'.join(out), fixed


def _rebuild_listing(lines, page_of, i, j):
    """Lines i..j of the PDF's layout text as one code listing (see repair_split_code), or None when a
    section heading or prose (outside docstrings) lies in between."""
    in_doc = False
    for k in range(i, j + 1):
        if re.match(r'^\s*\d+(?:\.\d+)+\.?\s+[A-Z]', lines[k]):
            return None
        if not in_doc and len(lines[k].split()) >= 9 and not re.search(r'[=()\[\]#:\'"]', lines[k]):
            return None
        in_doc ^= len(re.findall(r"\'\'\'|’’’|\"\"\"", lines[k])) % 2 == 1
    # Each page of the listing keeps its own relative indentation; a continuation page starts at the
    # indentation the code had before the break: one deeper after ':', one shallower after return,
    # level with its if/try for else/elif/except/finally, at 0 for def/class/a #--- separator
    # Not code: page headers ('306   MULTIPROCESSING AND VECTORIZATION') and figure/table captions on a
    # page the listing runs across
    junk = lambda l: re.match(r'^\s*(\d+\s{3,}[A-Z][A-Z ,:&-]+|[A-Z][A-Z ,:&-]+\s{3,}\d+)\s*$', l) or \
        re.match(r'^\s*(?:FIGURE|TABLE|EXHIBIT|CHART)\s+[\dA-Z]+(?:\.\d+)*\s{2,}\S', l)
    code, page, offset = [], None, 0
    for k in range(i, j + 1):
        l = lines[k].replace('’', "'").replace('‘', "'").replace('–', '-').replace('−', '-').rstrip()  # typographic minus
        if junk(l):
            continue
        if page_of[k] != page:
            page = page_of[k]
            seg = [lines[n] for n in range(k, j + 1) if page_of[n] == page and lines[n].strip() and not junk(lines[n])]
            head = seg[0].strip() if seg else ''
            filled = [c for c in code if c.strip()]
            # the statement the code before the break belongs to: back past continuation lines (after a
            # trailing backslash or an unclosed bracket)
            n = len(filled) - 1
            while n > 0 and (filled[n - 1].rstrip().endswith('\\') or
                             sum(filled[n - 1].count(o) - filled[n - 1].count(c) for o, c in ('()', '[]', '{}')) > 0):
                n -= 1
            last = filled[n] if filled else None
            ind = lambda c: len(c) - len(c.lstrip())
            if last is None or re.match(r'(def|class)\b|#\s*[-—–]{3,}', head):
                target = 0
            elif re.match(r'(else|elif|except|finally)\b', head):
                opener = next((c for c in reversed(code) if c.strip() and ind(c) < ind(last)
                               and re.match(r'(if|elif|try|for|while|with)\b', c.strip())), None)
                target = ind(opener) if opener else max(ind(last) - 4, 0)
            else:
                target = ind(last) + (4 if last.rstrip().endswith(':') else 0)
                if re.match(r'(return|raise|break|continue|pass)\b', last.strip()):
                    target = max(target - 4, 0)
            offset = target - (len(seg[0]) - len(seg[0].lstrip()) if seg else 0)   # its first line continues
        code.append(' ' * max(len(l) - len(l.lstrip()) + offset, 0) + l.lstrip() if l.strip() else '')
    # A listing indented in steps other than 4 (the PDF's own spacing): steps of 4
    steps = sorted({len(c) - len(c.lstrip()) for c in code if c.strip()} - {0})
    if steps and steps[0] != 4 and all(x % steps[0] == 0 for x in steps):
        code = [' ' * ((len(c) - len(c.lstrip())) // steps[0] * 4) + c.lstrip() if c.strip() else '' for c in code]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(code)).strip('\n').split('\n')


_LISTING_CAPTION = re.compile(r'^\s*(?:snippet|listing|code(?: listing)?|program|algorithm)\s+(\d+(?:\.\d+)*)\b', re.I)


def _valid_python(code):
    """True when code parses as Python 3, or as Python 2 (print statements, xrange; older books use it)."""
    import ast
    py2 = re.sub(r'^(\s*(?:[^#\n]*:\s*)?)print\b\s*(?!\()(.*)$', r'\1print(\2)', code, flags=re.M)
    for src in (code, py2):
        try:
            ast.parse(src.replace('–', '-'))
            return True
        except (SyntaxError, ValueError):
            pass
    return False


def _valid_code(code):
    """Whether a listing is whole code: Python is parsed (Python 2 too), R by R's own parser when R is
    installed; otherwise, and for other languages, brackets and quotes must balance and no line may be
    prose. Catches listings cut off halfway or with text glued on."""
    if re.search(r'^\s*(?:def |class |import |from \S+ import |elif |print\b)|:\s*(?:#.*)?$', code, re.M) and \
            not re.search(r'<-|%>%|\bfunction\s*\(', code):
        return _valid_python(code)
    if re.search(r'<-|%>%|\bfunction\s*\(|\blibrary\(', code) and shutil.which('Rscript'):
        r = subprocess.run(['Rscript', '-e', 'invisible(parse(file("stdin")))'], input=code, capture_output=True,
                           text=True, timeout=60)
        return r.returncode == 0
    text = re.sub(r'#.*|//.*|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', '', code)   # no comments or strings
    if any(text.count(a) != text.count(b) for a, b in ('()', '[]', '{}')) or text.count('"') % 2 or text.count("'") % 2:
        return False
    return not any(len(l.split()) >= 9 and not re.search(r'[=()\[\]{}<>;:#$%&|]', l) for l in code.split('\n'))


def restore_listings(md, pdf_path):
    """Put back numbered code listings ('SNIPPET 16.4', 'Listing 3.1') that the converter lost or broke: the
    listing is read from the PDF's text layer under its caption, up to where the prose resumes, and replaces
    the code under the same caption in the note when that misses half its lines or isn't valid code while
    the PDF's listing is (_valid_code: Python, R, others); fragments of the listing right after it (a
    split-off docstring) go too.
    Returns (md, number restored)."""
    if not re.search(r'(?im)^\W*(?:snippet|listing|code|program|algorithm)\s+\d', md):
        return md, 0
    layout = subprocess.run(['pdftotext', '-layout', pdf_path, '-'], capture_output=True, text=True,
                            timeout=300).stdout
    lines, page_of = [], []
    for n, page in enumerate(layout.split('\f')):
        page_lines = page.split('\n')
        lines += page_lines
        page_of += [n] * len(page_lines)
    key = lambda l: re.sub(r'\s+', '', l.replace('’', "'").replace('‘', "'"))
    header = re.compile(r'^\s*(\d+\s{3,}[A-Z][A-Z ,:&-]+|[A-Z][A-Z ,:&-]+\s{3,}\d+)\s*$')
    keyword = re.compile(r'\s*(?:import|from|def|class|return|yield|for|if|elif|else|while|try|except|finally|with|'
                         r'print|raise|pass|break|continue|global|lambda|#|@)\b')
    prose = lambda l: not keyword.match(l) and (len(l.split()) >= 5 and not re.search(r'[=()\[\]#:\'"{}]', l)) or \
        re.match(r'^\s*\d+(?:\.\d+)+\.?\s+[A-Z]', l) or re.match(r'^\s*(?:FIGURE|TABLE|EXHIBIT)\s+\d', l) or \
        re.fullmatch(r'\s*[A-Z][A-Z ,:&-]{3,}', l) or re.match(r'^\s*\d+\s+https?://', l) or \
        (len(l.split()) >= 8 and l.rstrip().endswith('.') and not re.search(r'[=()\[\]#\'"]', l))
    restored = 0
    for c, cap in enumerate(lines):
        m = _LISTING_CAPTION.match(cap)
        if not m:
            continue
        i = c + 1
        while i < len(lines) and lines[i].strip() and lines[i].strip().isupper() and not re.search(r'[=(]', lines[i]):
            i += 1                                # caption continues in capitals
        j, k, in_doc = None, i, False
        while k < len(lines) and k < i + 400:
            l = lines[k]
            if not in_doc and (_LISTING_CAPTION.match(l) or (l.strip() and prose(l) and not header.match(l))):
                break                             # (a docstring's sentences are part of the listing)
            if l.strip() and not header.match(l):
                j = k
            in_doc ^= len(re.findall(r"'''|’’’|\"\"\"|”””", l)) % 2 == 1
            k += 1
        if j is None:
            continue
        code = _rebuild_listing(lines, page_of, i, j)
        if not code or len([x for x in code if x.strip()]) < 2:
            continue
        # The note's code under the same caption: its code blocks up to the next text
        # (the caption line itself, followed by code, not a sentence mentioning the listing)
        cm = next((x for x in re.finditer(rf'(?im)^\W*(?:snippet|listing|code(?: listing)?|program|algorithm)\s+'
                                          rf'{re.escape(m.group(1))}\b.*$', md)
                   if len(x.group(0).split()) <= 20 and re.match(r'\s*```', md[x.end():])), None)
        if not cm:
            continue
        blocks = re.compile(r'\s*(?:```[^\n]*\n.*?\n```[ \t]*\n?|---\s*\n)*', re.S).match(md, cm.end())
        assert blocks   # (...)* also matches nothing
        span = md[cm.end():blocks.end()]
        have = {key(x) for x in re.findall(r'^.*$', span, re.M)}
        want = [key(x) for x in code if len(x.strip()) > 3]
        note_code = '\n'.join(re.findall(r'```[^\n]*\n(.*?)\n```', span, re.S))
        mostly_there = want and sum(w in have for w in want) >= 0.5 * len(want)
        if not want or (mostly_there and _valid_code(note_code)):
            continue                              # the note's listing is fine
        if not _valid_code('\n'.join(code)):    # only a listing that is whole, valid code replaces the note's
            continue
        # Fragments of the same listing after it (a docstring split off as text or a further code block):
        # paragraphs whose every line is in the PDF's listing
        # (compared on words: the note may write the docstring with LaTeX); figures in between are kept
        words = lambda t: re.findall(r'[a-z0-9]+', re.sub(r'\\[a-zA-Z]+', ' ', t.lower()))
        listing_words = ' ' + ' '.join(words('\n'.join(code))) + ' '
        start = end = blocks.end()
        kept = []
        for para in re.finditer(r'(?s)\n*(.+?)(?:\n\s*\n|\Z)', md[start:]):
            text = para.group(1).strip()
            if re.match(r'!\[|\*\*(?:FIGURE|TABLE|EXHIBIT)\b', text):
                kept.append(text)
            elif text.strip('-` \n'):
                # a fragment's words run on, in order, in the listing (prose sharing its words doesn't)
                w = words(re.sub(r'```[^\n]*', '', text))
                if len(w) < 3 or f' {" ".join(w)} ' not in listing_words:
                    break
            end = start + para.end()                  # (positions count from the listing's end)
        md = (md[:cm.end()] + '\n\n```\n' + '\n'.join(code) + '\n```\n\n' + ''.join(k + '\n\n' for k in kept)
              + md[end:].lstrip('\n'))
        restored += 1
    return md, restored


def repair_split_code(md, pdf_path):
    """Rebuild code listings a converter split apart: at a page break (two code blocks with only blank lines
    or --- between them; the second often unindented), or at a docstring in typographic quotes (’’’):
    code block ending in quote debris, the docstring as paragraphs, then the rest of the code.
    The listing is taken from the PDF's text layer, from its first to its last code line, with its
    indentation; straight quotes, page headers left out. Returns (md, number repaired)."""
    blocks = list(re.finditer(r'^```[^\n]*\n(.*?)\n```[ \t]*$', md, re.S | re.M))
    broken = []
    for x, y in zip(blocks, blocks[1:]):
        a, b, gap = x.group(1).split('\n'), y.group(1).split('\n'), md[x.end():y.start()]
        page_break = all(l.strip() in ('', '---') for l in gap.split('\n'))   # nothing but page-break glue
        if gap.count('\n') <= 30 and not re.search(r'^#{1,6} ', gap, re.M) and (page_break or
                _QUOTE_DEBRIS.match(a[-1]) or any(_QUOTE_DEBRIS.match(l) for l in b[:3])):
            broken.append((x, y))
    if not broken:
        return md, 0
    layout = subprocess.run(['pdftotext', '-layout', pdf_path, '-'], capture_output=True, text=True,
                            timeout=300).stdout
    # pdftotext puts each page's leftmost text at column 0, so a listing's indentation shifts at a page
    # break; the body text's margin on each page is the fixed reference
    lines, page_of, prose = [], [], []
    for n, page in enumerate(layout.split('\f')):
        page_lines = page.split('\n')
        lines += page_lines
        page_of += [n] * len(page_lines)
        indents = [len(l) - len(l.lstrip()) for l in page_lines if len(l.split()) >= 8 and len(l.strip()) > 60]
        prose.append(max(set(indents), key=indents.count) if indents else None)
    key = lambda l: re.sub(r'_{3,}$', '', re.sub(r'\s+', '', l.replace('’', "'").replace('‘', "'")))  # no '_____' junk
    keys = [key(l) for l in lines]

    def where(k):
        """PDF lines matching k: exactly, else nearly (the converter can alter code, e.g. getYX → getXY)."""
        found = [n for n, x in enumerate(keys) if x == k]
        return found or [n for n, x in enumerate(keys) if x and abs(len(x) - len(k)) <= len(k) // 5
                         and difflib.SequenceMatcher(None, x, k).ratio() >= 0.85]
    out, pos, repaired = [], 0, 0
    for x, y in broken:
        if x.start() < pos:                     # part of a listing rebuilt already
            continue
        a, b = x.group(1).split('\n'), y.group(1).split('\n')
        first = next((key(l) for l in a if l.strip() and not _QUOTE_DEBRIS.match(l)), '')
        last = next((key(l) for l in reversed(b) if l.strip() and not _QUOTE_DEBRIS.match(l)), '')
        old = [key(l) for l in a + b if l.strip() and not _QUOTE_DEBRIS.match(l)]
        code = None
        # The same first line can open several listings (a function shown again, extended): use the
        # occurrence whose listing holds everything the two blocks held
        ends = set(where(last))
        for i in where(first):
            j = next((k for k in range(i + 1, min(i + 200, len(keys))) if k in ends), -1)
            if j < 0 or j - i + 1 > 1.5 * (len(a) + len(b) + md[x.end():y.start()].count('\n')) + 10:
                continue
            candidate = _rebuild_listing(lines, page_of, i, j)
            if candidate is None:
                continue
            have = {key(l) for l in candidate}
            if sum(k in have for k in old) >= 0.9 * len(old):
                code = candidate
                break
        if code is None:
            continue
        out += [md[pos:x.start()], '```\n' + '\n'.join(code) + '\n```']
        pos, repaired = y.end(), repaired + 1
    return ''.join(out) + md[pos:], repaired


_CONTINUED = re.compile(r'(?i)^\W*(?:(?:table|exhibit)\s+[\w.]+\W*)?(?:continued|continues|cont(?:\'?d|’d)?\.?)\W*$')


_FOOTNOTE_LINE = re.compile(r'^\s*(?:<sup>\d{1,3}</sup>|\[\^\w+\]:?|\d{1,3}\s)\s*\S')


def merge_split_tables(md):
    """Join a table split over pages: the next table follows with only blank lines, a --- divider and at
    most one '(continued)' line in between, has as many columns, and repeats the header, starts with a
    data row as its 'header' (mostly numbers, or shaped like the rows), or follows a '(continued)' line.
    Repeats for tables split over more than two pages. Returns (md, number merged)."""
    total = 0
    while True:
        md, merged = _merge_split_tables_once(md)
        total += merged
        if not merged:
            return md, total


def _trim_empty_columns(rows):
    """Table rows without the trailing columns that are empty in every row (converters add some)."""
    cells = [[c.strip() for c in r.strip().strip('|').split('|')] for r in rows]
    is_sep = lambda cs: all(re.fullmatch(r':?-+:?', c) for c in cs if c)
    width = max((max((n + 1 for n, c in enumerate(cs) if c), default=0) for cs in cells if not is_sep(cs)), default=0)
    if not width or all(len(cs) <= width for cs in cells):
        return rows
    return ['| ' + ' | '.join((cs + [''] * width)[:width]) + ' |' for cs in cells]


def _merge_split_tables_once(md):
    lines, out, merged, i = md.split('\n'), [], 0, 0
    cells = lambda l: [c.strip() for c in l.strip().strip('|').split('|')]
    is_row = lambda l: l.lstrip().startswith('|') and l.rstrip().endswith('|')
    is_sep = lambda l: is_row(l) and all(re.fullmatch(r':?-+:?', c) for c in cells(l) if c)
    numeric = lambda row: sum(bool(re.fullmatch(r'[-−+]?[\d.,]+%?|[-−+]?\.\d+', c.replace(' ', ''))) for c in row
                              if c) >= max(1, len([c for c in row if c]) / 2)
    while i < len(lines):
        out.append(lines[i])
        # end of a table: this row, with no row after it
        if is_row(lines[i]) and not (i + 1 < len(lines) and is_row(lines[i + 1])):
            start = len(out) - 1
            while start > 0 and is_row(out[start - 1]):
                start -= 1
            table = out[start:]
            j, glue, continued, footnotes = i + 1, [], False, []
            while j < len(lines) and len(glue) <= 6 and not is_row(lines[j]):
                if lines[j].strip() in ('', '---'):
                    glue.append(lines[j])
                elif _CONTINUED.match(lines[j].strip()) and not continued:
                    continued = True
                    glue.append(lines[j])
                elif _FOOTNOTE_LINE.match(lines[j]) or footnotes and not lines[j].lstrip().startswith('#'):
                    footnotes.append(lines[j])           # the page's footnote (and its next paragraph): a page
                    glue.append(lines[j])                # break; it goes below the joined table
                else:
                    break
                j += 1
            nxt = []
            k = j
            while k < len(lines) and is_row(lines[k]):
                nxt.append(lines[k])
                k += 1
            # (compared without trailing columns that are empty throughout: converters add some)
            if len(table) >= 3 and len(nxt) >= 2:
                table, nxt = _trim_empty_columns(table), _trim_empty_columns(nxt)
                out[start:] = table
                lines[j:k] = nxt
            # After '(continued)' with the same header (its filled cells), a part of another width is padded
            if (continued and len(table) >= 3 and len(nxt) >= 2 and is_sep(table[1]) and is_sep(nxt[1])
                    and [c.lower() for c in cells(nxt[0]) if c] == [c.lower() for c in cells(table[0]) if c]
                    and len(cells(nxt[0])) != len(cells(table[0]))):
                width = max(len(cells(table[0])), len(cells(nxt[0])))
                pad = lambda r: '| ' + ' | '.join((cells(r) + [''] * width)[:width]) + ' |'
                table = [pad(r) if not is_sep(r) else '|' + '|'.join(['---'] * width) + '|' for r in table]
                nxt = [pad(r) if not is_sep(r) else '|' + '|'.join(['---'] * width) + '|' for r in nxt]
                out[start:] = table
                lines[j:k] = nxt
            if (len(table) >= 3 and is_sep(table[1]) and j + 1 < len(lines) and is_row(lines[j]) and is_sep(lines[j + 1])
                    and len(cells(lines[j])) == len(cells(table[0])) and len(glue) <= 6):
                head2, head1 = cells(lines[j]), cells(table[0])
                same = [c.lower() for c in head2] == [c.lower() for c in head1]
                # Its 'header' is shaped like the first table's rows (e.g. a name, then numbers), not its header
                shape = lambda row: ['' if not c else 'n' if numeric([c]) else 't' for c in row]
                like_rows = shape(head2) == shape(cells(table[-1])) != shape(head1)
                if same or like_rows or numeric(head2) and not numeric(head1) or continued or footnotes:
                    rows = [] if same else [lines[j]]            # its 'header' is a data row
                    k = j + 2
                    while k < len(lines) and is_row(lines[k]):
                        rows.append(lines[k])
                        k += 1
                    out += rows
                    out[start:] = [r for n, r in enumerate(out[start:]) if not (n and is_sep(r) and is_sep(out[start + n - 1]))]
                    if footnotes:
                        lines[k:k] = [''] + footnotes
                    merged += 1
                    i = k
                    continue
        i += 1
    return '\n'.join(out), merged


def fix_list_markers(md):
    """List items that repeat the document's own marker (converters add a Markdown marker in front):
    '1. **4. Re-allocation:**' → '4. **Re-allocation:**' (the document's number; a list may start at any
    number, so 1, 2, 3 / 4, 5 split by a page break stays 4, 5), '- • Problem' → '- Problem', and items
    numbered '1.1' or '(a)', which Markdown can't number, as bullets that keep their label.
    Items labelled '(1)', '**(2)**' (also after a Markdown marker: '1. (1) …') become '1.', '2.' when they
    continue a sequence. Code blocks are left alone."""
    out, fence, last = [], False, 0
    for line in md.split('\n'):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        m = None if fence else re.match(r'^(\s*)(?:\d{1,3}[.)]\s+)?(?:\*\*\((\d{1,3})\)\*\*|__\((\d{1,3})\)__|\((\d{1,3})\))\s+(?=\S)', line)
        num = int(next(g for g in m.groups()[1:] if g)) if m else 0
        if m and num in (1, last + 1):
            last = num
            line = f'{m.group(1)}{last}. ' + line[m.end():]
        if not fence:
            line = re.sub(r'^(\s*)[-*+]\s+[•◦▪‣·●○■□]\s*', r'\1- ', line)
            line = re.sub(r'^(\s*)\d{1,3}[.)]\s+([*_]{0,2})(\d{1,3})[.)]\s+', r'\1\3. \2', line)
            line = re.sub(r'^(\s*)\d{1,3}[.)]\s+([*_]{0,2})(\d{1,3}(?:\.\d{1,3})+)\.?([*_]{0,2})\s+',
                          lambda m: f'{m.group(1)}- **{m.group(3)}** ' if not m.group(2) else
                          f'{m.group(1)}- {m.group(2)}{m.group(3)}{m.group(4)} ', line)
            line = re.sub(r'^(\s*)\d{1,3}[.)]\s+(?=\(?(?:[a-z]|[ivx]{1,4})\)\s)', r'\1- ', line)
        out.append(line)
    return '\n'.join(out)


_ROMAN = {'i': 1, 'v': 5, 'x': 10, 'l': 50}


def _roman(s):
    """The value of a lower-case Roman numeral up to l (50), or 0 when it isn't one."""
    if not re.fullmatch(r'l?x{0,3}(?:ix|iv|v?i{0,3})', s or '') or not s:
        return 0
    vals = [_ROMAN[c] for c in s]
    return sum(-v if i + 1 < len(vals) and v < vals[i + 1] else v for i, v in enumerate(vals))


def label_lists(md):
    """Paragraphs labelled (i), (ii), (iii)… or (a), (b), (c)… or i., ii., iii.… (pandoc writes LaTeX's
    enumerate[(i)] like that; Obsidian doesn't see a list in it) as list items that keep their label:
    '- (i) …'. Only a run of at least two labels in sequence that starts at (i) or (a), with no heading
    in between, counts; (i) is a Roman one or the letter after (h) depending on its neighbours. Code
    blocks are left alone."""
    lines = md.split('\n')
    marker = re.compile(r'^(\(([a-z]|[ivxl]{1,6})\)|([ivxl]{1,6})\.)(?:[ \t]+(?=\S)|[ \t]*$)')   # text may follow on the next line
    cands, fence = [], False                     # (line index, label, style)
    for i, line in enumerate(lines):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        elif fence:
            continue
        elif line.startswith('#'):
            cands.append((i, None, None))        # a heading ends a run
        elif (m := marker.match(line)) and (i == 0 or not lines[i - 1].strip()):
            cands.append((i, m.group(2) or m.group(3), 'paren' if m.group(2) else 'dot'))
    def follows(a, b, roman):
        if roman:
            return _roman(b) == _roman(a) + 1 > 1
        return len(a) == len(b) == 1 and ord(b) == ord(a) + 1
    k = 0
    while k < len(cands):
        i, label, style = cands[k]
        if label in ('i', 'a'):
            for roman in ((True, False) if label == 'i' else (False,)):
                run = [cands[k]]
                for nxt in cands[k + 1:]:
                    if nxt[1] is None or nxt[2] != style or not follows(run[-1][1], nxt[1], roman):
                        break
                    run.append(nxt)
                if len(run) >= 2:
                    for j, _, _ in run:
                        lines[j] = '- ' + lines[j]
                    k += len(run) - 1
                    break
        k += 1
    return '\n'.join(lines)


def drop_empty_quotes(md):
    """Remove blocks with nothing in them but line breaks: quotes of '> \\' or '>' lines and paragraphs
    of bare '\\' lines, which pandoc makes of LaTeX's \\\\ (in an empty quote or centre block, or left
    behind when a keywords line is taken out). Code blocks and $$ formula blocks are left alone."""
    parts = re.split(r'(^```.*?^```[ \t]*$|^\$\$.*?^\$\$[ \t]*$)', md, flags=re.S | re.M)
    for i in range(0, len(parts), 2):
        paras = re.split(r'(\n[ \t]*\n)', parts[i])
        for j in range(0, len(paras), 2):
            lines = paras[j].strip('\n').split('\n')
            if paras[j].strip() and all(re.fullmatch(r'[ \t]*(?:>[ \t]*)?\\?[ \t]*', l) for l in lines):
                paras[j] = ''
        parts[i] = re.sub(r'\n{3,}', '\n\n', ''.join(paras))
    return ''.join(parts)


def fix_reference_list(md):
    """Numbered references as one list: '- [1] …' → '- \\[1\\] …' (Obsidian renders '- [1] ', any single
    character in brackets, as a checkbox), and '[1] …' paragraphs in a run of two or more references, or
    next to such a list item, become list items too, without blank lines between them. Code blocks are
    left alone; '[1](…)' links and '[1]: …' definitions don't match."""
    lines, fence, refs = md.split('\n'), False, {}
    for i, line in enumerate(lines):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        m = None if fence else re.match(r'^(\s*)([-*+]\s+)?\\?\[(\d{1,4})\\?\]\s+(?=\S)', line)
        if m:
            refs[i] = m
    nonblank = lambda i, step: next((j for j in range(i + step, len(lines) if step > 0 else -1, step)
                                     if lines[j].strip()), None)
    keep = {i for i, m in refs.items() if m.group(2) or nonblank(i, -1) in refs or nonblank(i, 1) in refs}
    out, in_refs = [], False
    for i, line in enumerate(lines):
        if i in keep:
            m = refs[i]
            line, in_refs = f'{m.group(1)}- \\[{m.group(3)}\\] ' + line[m.end():], True
        elif not line.strip():
            if in_refs and nonblank(i, 1) in keep:
                continue
            in_refs = False
        out.append(line)
    return '\n'.join(out)


def join_page_breaks(md):
    """Paragraphs or list items cut in two by a page break, joined again: a text block that doesn't end
    like a sentence, followed by one that starts with a lowercase letter."""
    blocks = re.split(r'\n{2,}', md)
    plain = lambda b: bool(b) and not re.match(r'\s*(?:#|!\[|\||\$\$|>|```|~~~|<|\[\^)', b)
    out = []
    for b in blocks:
        if out and plain(out[-1]) and plain(b) and re.match(r'[a-z]', b) and not re.match(r'[a-z]\s+[A-Z]', b) \
                and not re.search(r'[.:;!?)\]"”*_`$]\s*$', out[-1]) and out[-1].count('```') % 2 == 0:
            # 'b Econometric Institute' (an affiliation's footnote letter) is not a continued sentence
            if re.search(r'[a-z]-\s*$', out[-1]):    # a word hyphenated across the break: presenta- / tion
                out[-1] = re.sub(r'-\s*$', '', out[-1]) + b.lstrip()
            else:
                out[-1] = out[-1].rstrip() + ' ' + b.lstrip()
        else:
            out.append(b)
    return '\n\n'.join(out)


def restore_tex_escapes(md):
    """LaTeX commands read as escapes somewhere upstream (JSON from an LLM step): \\frac as form feed + 'rac',
    \\beta as backspace + 'eta', \\rho as carriage return + 'ho', \\theta as tab + 'heta' inside a formula."""
    md = md.replace('\x0c', '\\f').replace('\x08', '\\b')
    md = re.sub(r'\r(?=[a-z])', r'\\r', md)          # not a Windows line ending
    return re.sub(r'\$[^$\n]*\$', lambda m: m.group(0).replace('\t', '\\t'), md)


def _clean_pdf_markdown(md, images, pdf_path=None):
    """Tidy marker/Datalab output for Obsidian: remove page anchors and links, descriptions without
    an image, and figures detected twice; split image descriptions that wrap other images; warn
    about display equations that won't render."""
    md = unescape_in_html(notes.sup_symbols(md))
    md = restore_tex_escapes(md)
    md = join_page_breaks(fix_list_markers(md))
    md, _ = merge_split_tables(md)
    # The AI step sometimes wraps one panel's image inside another's description:
    # ![Description 1: ![](a.jpeg) | Description 2: caption](b.jpeg) -> both images
    md = re.sub(r'!\[Description \d+: (!\[[^\]]*\]\([^)\s]+\)).*?\]\(([^)\s]+\.(?:jpe?g|png|gif|webp))\)',
                r'\1\n\n![](\2)', md, flags=re.S)
    md = _separate_inline_math(md)
    md = _tags_out_of_environments(_attach_equation_numbers(md))
    md = _bold_titles_to_headings(md)
    md = _normalize_heading_levels(md)
    md = repair_equations(md, pdf_path)
    md = re.sub(r'!\[[^\]]*\]\(\s*\)[ \t]*\n*', '', md)
    md = re.sub(r'<span id="[^"]*">\s*</span>', '', md)
    md = re.sub(r'\[((?:\\.|[^\]\\])*)\]\(#page-[\d-]+\)',
                lambda m: re.sub(r'\\([\[\]])', r'\1', m.group(1)), md)
    return pdf_convert._drop_duplicate_images(md, images)

# Numbered headings: (kind, pattern). A marker's punctuation ('.', ')', ':', a dash or none) is part of its
# style, so '1.' sections and '1)' items can be different levels. First match wins.
_P = r'(?:[.):]|\s*[-–—])'   # punctuation after a marker
_HEADING_STYLES = [
    ('upper3',  re.compile(r'^(?:Appendix\s+)?[A-Z]\.\d{1,2}\.\d{1,2}[.):]?\s')),   # appendix sections: A.1.1
    ('upper2',  re.compile(r'^(?:Appendix\s+)?[A-Z]\.\d{1,2}[.):]?\s')),              # A.1, Appendix B.1.
    ('appendix', re.compile(r'^(?:[A-Z][.):]?\s+)?Appendix\b()')),        # "Appendix B", "A Appendix: Details"
    ('arabic3', re.compile(r'^\d{1,2}\.\d{1,2}\.\d{1,2}[.):]?\s')),
    ('arabic2', re.compile(r'^\d{1,2}\.\d{1,2}[.):]?\s')),
    ('arabic',  re.compile(rf'^\d{{1,2}}({_P}?)\s+\S')),
    ('roman',   re.compile(rf'^[IVX]{{1,5}}({_P})\s')),
    ('upper',   re.compile(rf'^[A-Z]({_P})\s')),
    ('lroman',  re.compile(rf'^[ivx]{{1,5}}({_P})\s')),
    ('lower',   re.compile(rf'^[a-z]({_P})\s')),
    ('pnum',    re.compile(r'^\(\d{1,2}\)()\s')),
    ('proman',  re.compile(r'^\([ivx]{1,4}\)()\s')),
    ('plower',  re.compile(r'^\([a-z]\)()\s')),
]
# A one-letter roman numeral right after the previous letter is that letter: "I." after "H.", "(i)" after "(h)"
_LETTER_OF = {'roman': 'upper', 'lroman': 'lower', 'proman': 'plower'}

# Letters and roman numerals without punctuation ("A Introduction", "IV Results"): only numbering when
# the document has two of them in sequence, since "A Model of Trading" also starts with a letter
_BARE_STYLES = [('roman',  re.compile(r'^([IVX]{1,5})\s+[A-Z]')),
                ('upper',  re.compile(r'^([A-Z])\s+[A-Z]')),
                ('lroman', re.compile(r'^([ivx]{1,4})\s+[A-Za-z]')),
                ('lower',  re.compile(r'^([a-z])\s+[A-Za-z]'))]

def _marker_value(kind, marker):
    if kind in ('roman', 'lroman'):
        vals = {'i': 1, 'v': 5, 'x': 10}
        n = [vals[c] for c in marker.lower()]
        return sum(-v if i + 1 < len(n) and v < n[i + 1] else v for i, v in enumerate(n))
    return ord(marker.lower()) - ord('a') + 1

def _heading_style(title):
    """(kind, style) of a numbered heading, e.g. ('upper', 'upper:') for 'A: Data'; None if not numbered."""
    for kind, rx in _HEADING_STYLES:
        m = rx.match(title)
        if m:
            punct = (m.group(1) or '').strip() if m.groups() else ''
            return kind, kind + ('-' if punct in ('-', '–', '—') else punct)
    return None

def _bare_numbering(titles):
    """{index: kind} for headings numbered without punctuation, where that kind has two markers in sequence."""
    seen = {}
    for i, t in enumerate(titles):
        if _heading_style(t):
            continue
        for kind, rx in _BARE_STYLES:
            m = rx.match(t)
            if m:
                seen.setdefault(kind, []).append((i, _marker_value(kind, m.group(1))))
                break
    out = {}
    for kind, hits in seen.items():
        vals = {v for _, v in hits}
        if any(v + 1 in vals for v in vals):
            out.update({i: kind for i, _ in hits})
    return out

def _normalize_heading_levels(md):
    """Give numbered section headings consistent levels (marker guesses levels from font size).
    Numbering can be 1 / I / i / A / a followed by '.', ')', ':', a dash or nothing, or (1) / (i) / (a).
    The style that comes first is the main level and each style that appears later one level deeper;
    '2.1' always sits right below '2.' and '2.1.1' below that. Main sections become ##, right below
    the note's title. Appendices ('Appendix B', 'A Appendix: ...') are main sections and A.1 / A.1.1 sit
    like 2.1 / 2.1.1. Only for documents with at least two headings in the main style."""
    matches = list(re.finditer(r'^(#{1,6}) +(.+)$', md, re.M))
    titles = [re.sub(r'[*_]', '', m.group(2)).strip() for m in matches]
    bare = _bare_numbering(titles)
    found, prev_letter = [], {}
    for i, (m, t) in enumerate(zip(matches, titles)):
        ks = _heading_style(t) or ((bare[i], bare[i]) if i in bare else None)
        if not ks:
            continue
        kind, style = ks
        letter = re.match(r'^\(?([A-Za-z])(?:[.):]|\s)', t)
        if kind in _LETTER_OF and letter:
            punct = style[len(kind):]
            prev = prev_letter.get(_LETTER_OF[kind] + punct)
            if prev and ord(letter.group(1)) == ord(prev) + 1:
                kind, style = _LETTER_OF[kind], _LETTER_OF[kind] + punct
        if kind in _LETTER_OF.values() and letter:
            prev_letter[style] = letter.group(1)
        found.append((m.start(1), m.end(1), kind, style))
    if not found:
        return md
    order = []
    for *_, kind, style in found:
        if kind not in ('arabic2', 'arabic3', 'upper2', 'upper3', 'appendix') and style not in order:
            order.append(style)
    deeper = [s for s in ('arabic2', 'arabic3') if any(f[3] == s for f in found)]
    first_arabic = next((i for i, s in enumerate(order) if s.startswith('arabic')), None)
    if first_arabic is not None:        # 2.1 and 2.1.1 sit directly below 2.
        order[first_arabic + 1:first_arabic + 1] = deeper
    else:
        order += deeper
    if not order or sum(1 for f in found if f[3] == order[0]) < 2:
        return md
    # Appendix numbering follows the main numbering: Appendix = main level, A.1 = 2.1, A.1.1 = 2.1.1
    level = {'appendix': 0, 'upper2': 1, 'upper3': 2}
    for a, b, kind, style in reversed(found):
        depth = level[kind] if kind in level else order.index(style)
        md = md[:a] + '#' * min(2 + depth, 6) + md[b:]
    return md

def _bold_titles_to_headings(md):
    """A bold line on its own that is a section title ('**Appendix C. Relaxing ...**', '**3. Results**',
    '**2.1 Data**') becomes a heading; marker sometimes outputs titles as bold text. Its level is
    set by _normalize_heading_levels (appendices: ##)."""
    title = (r'(?:Appendix\s+(?:[A-Z]|\d{1,2})\b|\d{1,2}\.\d{1,2}\.?\s|(?:\d{1,2}|[IVX]{1,5}|[A-Z])[.):]\s)'
             r'[^*\n]{2,120}?')
    return re.sub(rf'(?:^|(?<=\n\n))\*\*({title})\*\*[ \t]*(?=\n\n|\n?$)',
                  lambda m: '## ' + m.group(1).strip(), md)

def _attach_equation_numbers(md):
    """Equation numbers the converter left outside their formula, put back as \\tag{N}: a '(17)' or
    '\\quad (18)' line right after a $$ block, a '\\quad (19)' at the end of the formula itself, and a
    table whose rows are only '| $formula$ | (4) |' (the number in its own cell; the norm bars
    '\\|' that the table cells swallowed, left as '\\ ', are restored)."""
    num = r'\((\d{1,3}[a-z]?)\)'
    tagged = lambda body, n: body if '\\tag' in body else body.rstrip() + f' \\tag{{{n}}}'
    lines, out, i = md.split('\n'), [], 0
    while i < len(lines):
        line = lines[i]
        if line.strip() == '$$':                             # a display block
            j = next((k for k in range(i + 1, len(lines)) if lines[k].strip() == '$$'), None)
            if j is None:
                out.append(line); i += 1; continue
            body = '\n'.join(lines[i + 1:j])
            m = re.search(rf'(?:\\q?quad\s*|,\s*)+{num}\s*[.,]?\s*$', body)
            if m and '\\tag' not in body:
                body = tagged(body[:m.start()], m.group(1))
            k = j + 1
            if k < len(lines) and not lines[k].strip():
                k += 1
            after = re.fullmatch(rf'\s*(?:\\q?quad\s*)*{num}\s*', lines[k]) if k < len(lines) else None
            if after and '\\tag' not in body:
                body, j = tagged(body, after.group(1)), k
            out += ['$$', body, '$$']
            i = j + 1
            continue
        if line.startswith('|'):                             # a table of numbered formulas only
            j = i
            while j < len(lines) and lines[j].startswith('|'):
                j += 1
            rows = [l for l in lines[i:j] if not re.fullmatch(r'[|\s:-]+', l)]
            eqs = [re.fullmatch(rf'\|(?:\s*\|)*\s*\$([^$]+)\$\s*\|\s*{num}\s*\|', r) for r in rows]
            if rows and all(eqs):
                for m in eqs:
                    body = m.group(1).strip()
                    if body.count('\\ ') % 2 == 0:
                        body = body.replace('\\ ', '\\|')
                    out += ['$$', f'{body} \\tag{{{m.group(2)}}}', '$$', '']
                i = j
                continue
            out += lines[i:j]
            i = j
            continue
        out.append(line)
        i += 1
    return '\n'.join(out)


def _tags_out_of_environments(md):
    """Obsidian's math renderer rejects \\tag inside aligned/split/gathered/...: move a single tag
    after \\end{...}; with several tags, write the numbers as text, e.g. '\\qquad (5.11)'."""
    env = r'(aligned|align\*?|gathered|split|array|cases|[pbv]?matrix)'

    def fix(m):
        inner = m.group(2)
        tags = re.findall(r'\\tag\*?\{([^}]*)\}', inner)
        if not tags:
            return m.group(0)
        if len(tags) == 1:
            inner = re.sub(r'\s*\\tag\*?\{[^}]*\}', '', inner)
            return f'\\begin{{{m.group(1)}}}{inner}\\end{{{m.group(1)}}} \\tag{{{tags[0]}}}'
        inner = re.sub(r'\\tag\*?\{([^}]*)\}', r'\\qquad (\1)', inner)
        return f'\\begin{{{m.group(1)}}}{inner}\\end{{{m.group(1)}}}'
    return re.sub(rf'\\begin\{{{env}\}}(.*?)\\end\{{\1\}}', fix, md, flags=re.S)

def _separate_inline_math(md):
    """'$s^1$$d$' (two inline formulas side by side) reads as a display-equation marker in
    Obsidian; put a space between them. Lines that are display equations are left alone."""
    return '\n'.join(l if l.lstrip().startswith('$$') else re.sub(r'(\$[^$\n]+?)\$\$(?=[^$\s][^$\n]*\$)', r'\1$ $', l)
                     for l in md.split('\n'))

def _display_equations(md):
    """Contents of display equations: $$ on its own lines around them, or around a whole line."""
    return (re.findall(r'^[ \t]*\$\$[ \t]*\n(.*?)\n[ \t]*\$\$[ \t]*$', md, re.S | re.M) +
            re.findall(r'^[ \t]*\$\$(?!\s*$)(.+?)\$\$[ \t]*$', md, re.M))

_EQ_LEFT, _EQ_RIGHT = re.compile(r'\\left(?![a-zA-Z])'), re.compile(r'\\right(?![a-zA-Z])')
# Formula tokens: environments, row breaks, \left/\right with their delimiter, escaped braces, commands, text
_EQ_TOKEN = re.compile(r'\\begin\{[^{}]*\}|\\end\{[^{}]*\}|\\\\(?:\[[^\]]*\])?'
                       r'|\\(?:left|right)\s*(?:\\[{}|]|\\[a-zA-Z]+|[^a-zA-Z\s\\])'
                       r'|\\[{}]|\\[a-zA-Z]+|\\.|[{}&]|[^\\{}&]+', re.S)


def _eq_unbalanced(eq):
    """True when a formula's braces or \\left/\\right don't pair up (Obsidian can't render it)."""
    return (len(re.findall(r'(?<!\\)\{', eq)) != len(re.findall(r'(?<!\\)\}', eq)) or
            len(_EQ_LEFT.findall(eq)) != len(_EQ_RIGHT.findall(eq)))


def balance_equation(eq):
    """A formula with its braces and \\left/\\right paired, so it renders: a missing } or \\right.
    goes where its group ends (end of the formula before closing punctuation, a row break or &, or an
    environment's end), a stray } is dropped, and a \\right without \\left gets \\left. at the start
    of its group. The brackets may not land exactly where the author had them, but it renders."""
    cut = len(eq.rstrip(' \t\n.,;'))           # closing punctuation stays last
    body, tail = eq[:cut], eq[cut:]
    out, stack = [], []                       # stack: [kind, position in out], kind '{', 'left' or 'env'
    def close_lefts():                        # \left…\right can't cross a row, a column or an environment
        while stack and stack[-1][0] == 'left':
            stack.pop()
            out.append(r'\right.')
    for tok in _EQ_TOKEN.findall(body):
        if tok.startswith('\\begin{'):
            stack.append(['env', len(out)])
        elif tok.startswith('\\end{'):
            while stack and stack[-1][0] != 'env':
                out.append(r'\right.' if stack.pop()[0] == 'left' else '}')
            if stack:
                stack.pop()
        elif tok.startswith('\\\\') or tok == '&':
            close_lefts()
        elif tok == '{':
            stack.append(['{', len(out)])
        elif tok == '}':
            close_lefts()
            if not (stack and stack[-1][0] == '{'):
                continue                      # a } without its {
            stack.pop()
        elif _EQ_LEFT.match(tok):
            stack.append(['left', len(out)])
        elif _EQ_RIGHT.match(tok):
            if stack and stack[-1][0] == 'left':
                stack.pop()
            else:                             # no \left in this group: open one at its start
                out.insert(stack[-1][1] + 1 if stack else 0, r'\left.')
        out.append(tok)
    while stack:
        kind = stack.pop()[0]
        out.append({'left': r'\right.', '{': '}', 'env': ''}[kind])
    return ''.join(out) + tail


# Formula check with MathJax, the engine Obsidian renders math with: installed once with npm into this
# folder (no global install); without Node the check falls back to pairing brackets
MATHJAX_DIR = '~/.cache/defuddle/mathjax'
_MATHJAX_VERSION = '3.2.2'
_MATHJAX_CHECK = r"""// JSON list of TeX formulas on stdin -> JSON list: null when it renders, else MathJax's error message
const {mathjax} = require('mathjax-full/js/mathjax.js');
const {TeX} = require('mathjax-full/js/input/tex.js');
const {SVG} = require('mathjax-full/js/output/svg.js');
const {liteAdaptor} = require('mathjax-full/js/adaptors/liteAdaptor.js');
const {RegisterHTMLHandler} = require('mathjax-full/js/handlers/html.js');
const {AllPackages} = require('mathjax-full/js/input/tex/AllPackages.js');
RegisterHTMLHandler(liteAdaptor());
// noundefined/noerrors would draw an unknown command or an error in red instead of reporting it
const packages = AllPackages.filter(p => !['noundefined', 'noerrors'].includes(p));
const doc = mathjax.document('', {InputJax: new TeX({packages, formatError: (jax, err) => { throw err; }}),
                                  OutputJax: new SVG({fontCache: 'none'})});
let input = '';
process.stdin.on('data', d => input += d).on('end', () => {
  process.stdout.write(JSON.stringify(JSON.parse(input).map(tex => {
    try { doc.convert(tex, {display: true}); return null; } catch (e) { return String(e.message || e); }
  })));
});
"""


def mathjax_errors(formulas):
    """MathJax's error message for each formula (None where it renders), or None when MathJax can't
    run (no Node). MathJax is installed with npm into MATHJAX_DIR the first time it is needed."""
    if not formulas:
        return []
    if not shutil.which('node'):
        return None
    folder = os.path.expanduser(MATHJAX_DIR)
    try:
        if not os.path.isdir(os.path.join(folder, 'node_modules', 'mathjax-full')):
            if not shutil.which('npm'):
                return None
            print('Installing MathJax for the formula check (once)...', file=sys.stderr)
            os.makedirs(folder, exist_ok=True)
            subprocess.run(['npm', 'install', '--silent', '--no-audit', '--no-fund', '--prefix', folder,
                            f'mathjax-full@{_MATHJAX_VERSION}'], capture_output=True, timeout=600)
            if not os.path.isdir(os.path.join(folder, 'node_modules', 'mathjax-full')):
                return None
        script = os.path.join(folder, 'check.js')
        if not os.path.exists(script) or open(script, encoding='utf-8').read() != _MATHJAX_CHECK:
            with open(script, 'w', encoding='utf-8', newline='\n') as f:
                f.write(_MATHJAX_CHECK)
        r = subprocess.run(['node', script], input=json.dumps(formulas), capture_output=True, text=True, timeout=300)
        errors = json.loads(r.stdout)
        return errors if len(errors) == len(formulas) else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _pdf_pages_text(path):
    """Text of each page of a PDF (pdftotext; pages split at form feeds), or []."""
    if not shutil.which('pdftotext'):
        return []
    try:
        return subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True, timeout=120).stdout.split('\f')
    except (OSError, subprocess.SubprocessError):
        return []


def _pdf_page_image(path, page):
    """One page of a PDF (1-based) as a 150 dpi JPEG, or None."""
    if not shutil.which('pdftoppm'):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        try:
            subprocess.run(['pdftoppm', '-f', str(page), '-l', str(page), '-r', '150', '-jpeg', '-singlefile',
                            path, os.path.join(tmp, 'page')], capture_output=True, timeout=60)
            with open(os.path.join(tmp, 'page.jpg'), 'rb') as f:
                return f.read()
        except (OSError, subprocess.SubprocessError):
            return None


def _prose(text):
    """Text without math, for finding it in a PDF's text layer (formulas come out jumbled there)."""
    return re.sub(r'\$\$.*?\$\$|\$[^$\n]*\$|\\[a-zA-Z]+|[*_#>|]', ' ', text, flags=re.S)


def _eq_problem(eq):
    """What doesn't pair up in a formula, in words: 'one { more than }, one \\left without \\right'."""
    count = lambda n, a, b: f'{["", "one", "two", "three"][n] if n < 4 else n} {a} more than {b}'
    braces = len(re.findall(r'(?<!\\)\{', eq)) - len(re.findall(r'(?<!\\)\}', eq))
    lr = len(_EQ_LEFT.findall(eq)) - len(_EQ_RIGHT.findall(eq))
    parts = ([count(abs(braces), '{' if braces > 0 else '}', '}' if braces > 0 else '{')] if braces else []) + \
            ([count(abs(lr), '\\left' if lr > 0 else '\\right', '\\right' if lr > 0 else '\\left')] if lr else [])
    return ', '.join(parts)


def _equation_page(pages, before, after):
    """The PDF page (1-based) holding the prose around an equation: the page with the most of its
    distinctive words (4+ letters, the 40 before and after it), or None when no page clearly has them."""
    words = lambda t: re.findall(r'[a-z]{4,}', t.lower())
    key = set(words(_prose(before))[-40:] + words(_prose(after))[:40])
    if len(key) < 5:
        return None
    scores = [len(key & set(words(text))) for text in pages]
    best = max(range(len(scores)), key=scores.__getitem__, default=None)
    return best + 1 if best is not None and scores[best] >= max(5, 0.4 * len(key)) else None


def reread_equation(eq, before, after, pdf_path, pages, problem, error_of):
    """A display equation read again from its PDF page by the AI model (the page as an image), when
    the converted version doesn't render (problem: why, e.g. MathJax's error). The page is found by the
    prose around the equation. If the answer still has an error (error_of: MathJax's message or None),
    the model gets it back, up to 3 rounds. None unless the result renders and is clearly the same equation."""
    page = _equation_page(pages, before, after)
    image = _pdf_page_image(pdf_path, page) if page else None
    if not image:
        return None
    words = lambda t: [w for w in re.findall(r'[a-z0-9]+', t.lower()) if len(w) > 2]
    before_w, after_w = words(_prose(before))[-8:], words(_prose(after))[:8]
    compact = lambda t: re.sub(r'\s+', '', t)
    current, why = eq, problem
    for _ in range(3):
        prompt = (f'This image is page {page} of a paper. It has a display equation right after the text '
                  f'"…{" ".join(before_w)}" and before "{" ".join(after_w)}…". This is our transcription of it:\n\n{current}\n\n'
                  f'It does not render: {why}. Compare it with the equation in the image and reply with the complete, '
                  'corrected equation in LaTeX that renders without errors in MathJax: every { closed by }, every \\left '
                  'paired with a \\right in the same row, every environment closed, and only standard commands (write '
                  'out any command MathJax does not know, e.g. a macro the paper defined itself). Keep our style and the '
                  'equation number as in our transcription, and restore anything missing (exponents, primes, brackets). '
                  'Reply with only the LaTeX, without $$, \\[ \\] or code fences.')
        try:
            reply = llm.ai_request(prompt, timeout=120, image=('image/jpeg', image))
        except Exception:
            return None
        new = re.sub(r'^\s*(?:```\w*|\$\$|\\\[)\s*|\s*(?:```|\$\$|\\\])\s*$', '', reply or '').strip()
        if not new or difflib.SequenceMatcher(None, compact(eq), compact(new)).ratio() < 0.6:
            return None                           # not recognisably the same equation
        why = error_of(new)
        if not why:
            end = re.search(r'[.,;]\s*$', eq)     # the sentence's punctuation after the equation
            return new + end.group(0).strip() if end and not re.search(r'[.,;]\s*$', new) else new
        current = new                             # still an error: show the model its answer and the new error
    return None

def repair_equations(md, pdf_path=None):
    """Display equations that won't render in Obsidian, found with MathJax (mathjax_errors; without it,
    by unpaired braces or \\left/\\right): read again from the PDF page with the problem described
    (reread_equation) when the PDF is at hand, else, for bracket problems, made renderable by
    balance_equation. A WARNING names what was closed or is still broken, to check against the PDF."""
    patterns = ((r'^[ \t]*\$\$[ \t]*\n(.*?)\n[ \t]*\$\$[ \t]*$', re.S | re.M), (r'^[ \t]*\$\$(?!\s*$)(.+?)\$\$[ \t]*$', re.M))
    formulas = [m.group(1) for pattern, flags in patterns for m in re.finditer(pattern, md, flags)]
    errors = mathjax_errors(formulas)
    if errors is None:                        # no MathJax: unpaired brackets are what we can see
        problems = {eq: _eq_problem(eq) for eq in formulas if _eq_unbalanced(eq)}
        error_of = lambda tex: _eq_problem(tex) or None
    else:
        problems = {eq: (f'MathJax says "{err}"' + (f' ({_eq_problem(eq)})' if _eq_unbalanced(eq) else ''))
                    for eq, err in zip(formulas, errors) if err}
        def error_of(tex):
            err = (mathjax_errors([tex]) or [None])[0]
            return (f'MathJax says "{err}"' if err else '') or (_eq_problem(tex) if _eq_unbalanced(tex) else None)
    if not problems:
        return md
    reread, fixed, failed, pages = [], [], [], None
    def label(eq):
        num = re.search(r'(?:\\tag\{|\()(\d+[a-z]?)[)}]\s*$', eq.strip())
        return f'({num.group(1)})' if num else repr(eq.strip()[:40] + '…')
    def fix(eq, before, after):
        nonlocal pages
        if eq not in problems:
            return eq
        if pdf_path:
            pages = _pdf_pages_text(pdf_path) if pages is None else pages
            new = reread_equation(eq, before, after, pdf_path, pages, problems[eq], error_of)
            if new:
                reread.append(label(eq))
                return new
        new = balance_equation(eq) if _eq_unbalanced(eq) else eq
        if new != eq and not error_of(new):
            fixed.append(label(eq))
            return new
        failed.append(f'{label(eq)}: {problems[eq]}')
        return eq
    for pattern, flags in patterns:
        out, pos = [], 0
        for m in re.finditer(pattern, md, flags):
            out += [md[pos:m.start(1)], fix(m.group(1), md[max(0, m.start() - 800):m.start()], md[m.end():m.end() + 800])]
            pos = m.end(1)
        md = ''.join(out) + md[pos:]
    if reread:
        print(f'Read {len(reread)} display equation(s) again from the PDF page, as the converted version '
              f'did not render: {", ".join(reread[:10])}', file=sys.stderr)
    if fixed:
        print(f'WARNING: closed unpaired brackets in {len(fixed)} display equation(s) so they render: '
              f'{", ".join(fixed[:10])}; check them against the PDF.', file=sys.stderr)
    if failed:
        print(f'WARNING: {len(failed)} display equation(s) won\'t render in Obsidian: {"; ".join(failed[:10])}; '
              'check them against the PDF.', file=sys.stderr)
    return md

def unescape_in_html(md):
    """Markdown escapes inside inline HTML (marker writes <sup>\\*</sup>): Obsidian shows the backslash,
    so it is dropped before punctuation (LaTeX commands are left alone)."""
    return re.sub(r'<(sup|sub|span|small|mark|u|ins|del)\b([^>]*)>(.*?)</\1>',
                  lambda m: f'<{m.group(1)}{m.group(2)}>' + re.sub(r'\\([`*_\[\]()#+\-.!|~])', r'\1', m.group(3))
                            + f'</{m.group(1)}>', md, flags=re.S)

def _latex_braced_arg(content, cmd):
    """Extract the content of \\cmd{...} with proper nested-brace handling."""
    m = re.search(r'\\' + re.escape(cmd) + r'\s*\{', content)
    if not m:
        return ''
    start = m.end()
    depth = 1
    i = start
    while i < len(content) and depth:
        if content[i] == '{':
            depth += 1
        elif content[i] == '}':
            depth -= 1
        i += 1
    return content[start:i - 1]

def _latex_strip_markup(s):
    """Remove LaTeX commands/braces, leaving plain text."""
    s = re.sub(r'\$[^$]*\$', '', s)           # strip inline math ($^1$, $^{1,2}$, etc.)
    # Remove \cmd{...} recursively (won't handle deep nesting but good enough)
    for _ in range(5):
        s = re.sub(r'\\[a-zA-Z]+\{([^{}]*)\}', r'\1', s)
    s = re.sub(r'\\[a-zA-Z]+\s*', '', s)
    s = re.sub(r'[{}]', '', s)
    s = re.sub(r'\s+', ' ', s)
    return s.strip()

_LATEX_ACCENTS = {"'": '\u0301', '`': '\u0300', '"': '\u0308', '^': '\u0302', '~': '\u0303', '=': '\u0304',
                  '.': '\u0307', 'u': '\u0306', 'v': '\u030c', 'H': '\u030b', 'c': '\u0327', 'k': '\u0328', 'r': '\u030a'}


def _latex_accents(text):
    """LaTeX accent commands as letters: L\\'opez, L\\'{o}pez, {\\'o} -> López; \\"u -> ü, \\c{c} -> ç, \\v{s} -> š."""
    def accent(m):
        letter = 'i' if m.group(2) in ('\\i', '{\\i}') else m.group(2).strip('{}')
        return unicodedata.normalize('NFC', letter + _LATEX_ACCENTS[m.group(1)])
    text = re.sub(r'\{?\\([\'`"^~=.])\s*(\{?(?:\\i|[A-Za-z])\}?)\}?', accent, text)
    text = re.sub(r'\{?\\([uvHckr])\s*(\{(?:\\i|[A-Za-z])\}|\s[A-Za-z])\}?', lambda m: accent(
        re.match(r'(.)(.*)', m.group(1) + m.group(2).strip())), text)
    return text


def _fuller_names(crossref, latex):
    """True when the LaTeX source names the same people as Crossref (same last names, same order) and
    writes out first names that Crossref only gives as initials ('R. Cont' -> 'Rama Cont')."""
    if not crossref or len(crossref) != len(latex):
        return False
    last = lambda n: vault._slug(n.split()[-1]) if n.split() else ''
    if [last(a) for a in crossref] != [last(b) for b in latex]:
        return False
    initials = lambda n: bool(re.match(r'^(?:[A-Z]\.\s*-?)+\s', n + ' '))
    return any(initials(a) and not initials(b) for a, b in zip(crossref, latex))


def _metadata_from_latex(tex_path):
    """Extract title and authors from a LaTeX source file."""
    try:
        with open(tex_path, encoding='utf-8', errors='replace') as f:
            content = f.read()

        raw_title = _latex_accents(_latex_braced_arg(content, 'title'))
        # Strip reference/footnote-marker commands entirely (don't preserve their content)
        raw_title = re.sub(r'\\(?:tnoteref|fnref|corref|thanks)\{[^{}]*\}', '', raw_title)
        title = _latex_strip_markup(raw_title)

        # Handle both \author{name\and name} and \author[label]{name} (Elsevier style)
        authors = []
        # Elsevier: multiple \author[...]{Name} lines
        elsevier = re.findall(r'\\author\[[^\]]*\]\{([^}]+)\}', content)
        if elsevier:
            for name in elsevier:
                name = _latex_strip_markup(_latex_accents(name))
                if name:
                    authors.append(name)
        else:
            raw_author = _latex_accents(_latex_braced_arg(content, 'author'))
            raw_author = re.sub(r'\\(?:thanks|tnoteref|fnref|corref)\{[^{}]*\}', '', raw_author)
            raw_author = re.sub(r'(?<!\\)%.*', '', raw_author)                              # comments
            raw_author = re.sub(r'\\(?:[hv]space\*?\{[^{}]*\}|footnotemark(?:\[[^\]]*\])?)', '', raw_author)
            raw_author = re.sub(r'\\(L|l|O|o|ss)(?:\{\}|\b\s*)',                             # \L{}ukasz → Łukasz
                                lambda m: {'L': 'Ł', 'l': 'ł', 'O': 'Ø', 'o': 'ø', 'ss': 'ß'}[m.group(1)], raw_author)
            # \and, \And, \AND separate authors; within one, lines after \\ are affiliations and e-mails
            for name in re.split(r'\\and\b', raw_author, flags=re.I):
                name = _latex_strip_markup(re.split(r'\\\\', name.strip())[0])
                # several people in one part: 'Rama Cont, Arseniy Kukanov and Sasha Stoikov' (each piece
                # a name of two words or more, so 'Smith, John' stays one person)
                people = [p for p in re.split(r'\s*,\s*(?:and\s+)?|\s+and\s+', name) if p]
                if len(people) > 1 and all(2 <= len(p.split()) <= 4 and p[0].isupper() for p in people):
                    authors.extend(people)
                elif name:
                    authors.append(name)

        abstract_m = re.search(r'\\begin\{abstract\}(.*?)\\end\{abstract\}', content, re.DOTALL)
        abstract = abstract_m.group(1).strip() if abstract_m else _latex_braced_arg(content, 'abstract')
        abstract = _latex_strip_markup(abstract)

        return {'title': title, 'authors': authors, 'published': '', 'journal': '',
                'doi': '', 'abstract': abstract}
    except Exception:
        return {}

def _simple_table_cols(s, col_starts):
    """The cells of one simple-table line, cut at the separator line's column starts."""
    cols = []
    for j, start in enumerate(col_starts):
        end = col_starts[j + 1] if j + 1 < len(col_starts) else len(s)
        cols.append(s[start:end].strip() if start < len(s) else '')
    return cols

def _convert_simple_tables(md):
    """Convert pandoc simple tables (space-aligned) to pipe tables for Obsidian."""
    lines = md.split('\n')
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        # Separator line: only dashes and spaces, at least two dash groups
        if re.match(r'^\s*-{2,}(?:\s+-{2,})+\s*$', line) and i > 0:
            col_starts = [m.start() for m in re.finditer(r'-+', line)]
            if len(col_starts) >= 2:
                header_line = out.pop()
                header_cols = _simple_table_cols(header_line, col_starts)
                out.append('| ' + ' | '.join(c or ' ' for c in header_cols) + ' |')
                out.append('| ' + ' | '.join('---' for _ in col_starts) + ' |')
                i += 1
                while i < len(lines) and lines[i].strip() and not lines[i].strip().startswith(':'):
                    out.append('| ' + ' | '.join(c or ' ' for c in _simple_table_cols(lines[i], col_starts)) + ' |')
                    i += 1
                # Skip blank lines before caption
                while i < len(lines) and not lines[i].strip():
                    i += 1
                if i < len(lines) and lines[i].strip().startswith(':'):
                    out.append('')
                    out.append(lines[i].strip())
                    i += 1
                elif i < len(lines):
                    out.append('')          # no caption: the next paragraph keeps its blank line
                continue
        out.append(line)
        i += 1
    return '\n'.join(out)

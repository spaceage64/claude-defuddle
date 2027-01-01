"""RFCs from the RFC Editor."""

import bisect, html, re
from urllib.parse import urljoin
from lib import mdtext
from lib.web import compiled, ladder, parse


# ─── RFCs ─────────────────────────────────────────────────────────────────────
# RFC Editor HTML as markdown with its links. Older RFCs (before ~8650) are the text version in
# <pre> blocks with links added; newer ones (xml2rfc v3) are real HTML. Internal links travel as
# _LINK tokens (target, text) until the headings they point to are known.

_RFC_HTML = 'https://www.rfc-editor.org/rfc/rfc{}.html'
_LINK = re.compile('\ue000([^\ue001]*)\ue001([^\ue002]*)\ue002')
# Closing sections that some RFCs indent like body text (inside an appendix), so they aren't found by position
_RFC_END_HEADING = re.compile(r"(?:authors?|editors?|contributors?)'? addresse?s?|acknowledge?ments|contributors|"
                              r"full copyright statement|intellectual property", re.IGNORECASE)
# A line of program code (RFCs print their reference code at column 0, body text is indented 3)
_RFC_CODE = re.compile(r'^\s*(?:#\s*(?:include|define|undef|if|ifdef|ifndef|elif|else|endif|pragma)\b|/\*|\*/|\*(?:\s|$)|//|[{}]'
                       r'|.*[;{}]\s*(?:/\*.*\*/)?$|.*\*/$)')
# A line that starts a stretch of code (stricter: prose can end in ';' too)
_RFC_CODE_START = re.compile(r'^\s*(?:#\s*(?:include|define|undef|if|ifdef|ifndef|pragma)\b|/\*|//|[{}]\s*$|.*[=(].*;\s*(?:/\*.*\*/)?$)')
_RFC_LIST = re.compile(r'^(o|\*|-|\+|\(\w{1,4}(?:\.\w{1,3})*\)|\w{1,3}[.)]|\[[\w][\w.+-]*\])(\s+)(?=\S)')


def _rfc_md_escape(text):
    """Escape what markdown would read as formatting in RFC prose."""
    text = re.sub(r'([\\`*\[\]])', r'\\\1', text)
    text = re.sub(r'(?<!\w)_|_(?!\w)', r'\\_', text)     # an underscore inside a word is never emphasis
    return re.sub(r'<(?=[A-Za-z/!])', r'\\<', text)


def _rfc_link(href, text, number, headings, refs):
    """A link token as markdown: another RFC, a heading in this note, or a web link."""
    if m := re.match(r'(?:\./|https?://www\.rfc-editor\.org/rfc/)?rfc(\d+)(?:\.\w+)?(#.*)?$', href):
        return f'[{text}]({_RFC_HTML.format(int(m.group(1)))}{m.group(2) or ""})'
    if href.startswith('#'):
        target = headings.get(href[1:].replace('\\_', '_')) or refs.get(href[1:].replace('\\_', '_'))
        if target:
            return f'[[#{target}|{text}]]'
        return f'[{text}]({_RFC_HTML.format(number)}{href})'
    return f'[{text}]({urljoin(_RFC_HTML.format(number), href)})'


def _rfc_render(text, number, headings, refs, code=False):
    """Text with link tokens: escaped prose with links, or (code) plain text."""
    out, pos = [], 0
    for m in _LINK.finditer(text):
        out.append(text[pos:m.start()] if code else _rfc_md_escape(text[pos:m.start()]))
        out.append(m.group(2) if code else _rfc_link(m.group(1), _rfc_md_escape(m.group(2)), number, headings, refs))
        pos = m.end()
    out.append(text[pos:] if code else _rfc_md_escape(text[pos:]))
    return ''.join(out)


def _rfc_grid_table(lines):
    """A +---+ grid table drawn in an RFC as a markdown table (grid_table), its text escaped."""
    return mdtext.grid_table(lines, escape=_rfc_md_escape)


def _rfc_front(left, right):
    """An RFC's header: the left column (series, number, category, ISSN) one entry per line, then
    the right one (authors, organisations, date) comma separated."""
    text = '\n'.join(_rfc_md_escape(l) for l in left)
    return text + ('\n\n' + _rfc_md_escape(', '.join(right)) if right else '')


def _rfc_v3_front(page):
    """The header of a newer RFC from its identifiers list, as _rfc_front."""
    dl = re.search(r'<dl id="identifiers">(.*?)</dl>', page, re.S)
    if not dl:
        return ''
    clean = lambda t: re.sub(r'\s+', ' ', mdtext.strip_tags(t, ' ')).strip()
    left, right, published = [], [], ''
    for label, value in re.findall(r'<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>', dl.group(1), re.S):
        label = clean(label).rstrip(':')
        if label == 'Authors':
            right += [clean(t) for t in re.findall(r'<div class="(?:author-name|org)">(.*?)</div>', value, re.S) if clean(t)]
        elif label == 'Published':
            published = clean(value)
        elif label == 'Stream':
            left.append(clean(value))
        else:
            left.append(f'{"Request for Comments" if label == "RFC" else label}: {clean(value)}')
    return _rfc_front(left, right + ([published] if published else []))


def _rfc_text_markdown(page, number):
    """Markdown from an older RFC's HTML (the text version in <pre> blocks)."""
    text = '\n'.join(re.findall(r'<pre[^>]*>(.*?)</pre>', page, re.S))
    text = re.sub(r'<span class="grey">.*?</span>', '\ue030', text, flags=re.S)   # page headers and footers: a page break
    text = re.sub(r'<span id="page-\d+"\s*></span>', '', text).replace('\f', '')
    text = re.sub(r'<span class="h(\d)">(.*?)</span>',                         # headings, with their section id
                  lambda m: '\ue010' + m.group(1) + '\ue011' + (i.group(1) if (i := re.search(r'id="([^"]+)"', m.group(2))) else '')
                  + '\ue011' + re.sub(r'<[^>]+>', '', m.group(2)), text, flags=re.S)
    text = re.sub(r'<a\s[^>]*\bid="(ref-[^"]+)"[^>]*>(.*?)</a>', '\ue020\\1\ue021\\2', text, flags=re.S)
    text = re.sub(r'<a\s[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
                  lambda m: '\ue000' + html.unescape(m.group(1)) + '\ue001' + re.sub(r'<[^>]+>', '', m.group(2)) + '\ue002',
                  text, flags=re.S)
    text = mdtext.strip_tags(text)
    visible = lambda l: re.sub('[\ue000-\ue021]', '', _LINK.sub(lambda m: m.group(2), l))
    # Page footers and headers the HTML doesn't mark: "Paxson, et al.  Standards Track  [Page 11]"
    page_line = re.compile(r'^\S.*\S\s{2,}\[Page \d+\]$|^RFC \d+\s{2,}.*\S\s{2,}\w+ \d{4}$')
    lines = [('\ue030' if page_line.match(visible(l).strip()) else l.rstrip()) for l in text.split('\n')]   # \ue030: page break

    # Pass 1: headings and blocks (consecutive non-blank lines), the section each one is in
    items, headings, refs, block, section = [], {}, {}, [], ''
    in_code = False      # inside program code printed at column 0 (until the next numbered heading)
    page_break = False   # a page break since the last block (code continues there without a blank line)
    def flush():
        nonlocal in_code, page_break
        if block:
            vis = [visible(l) for l in block]
            indent = min(len(v) - len(v.lstrip()) for v in vis)
            code = in_code and (indent != 3 or any(_RFC_CODE.match(v) for v in vis))
            in_code = code
            items.append(('code', section, (list(block), page_break)) if code else ('block', section, list(block)))
            block.clear()
            page_break = False
    started = False
    for i, line in enumerate(lines):
        if line == '\ue030':
            page_break = True
            continue
        if line.strip() == 'Abstract' and not started:
            flush()
            started, section = True, 'Abstract'
            items.append(('heading', 2, 'Abstract'))
            continue
        if m := re.match('^\\s*\ue010(\\d)\ue011([^\ue011]*)\ue011(.*)$', line):
            flush()
            in_code = False
            level, sid, title = int(m.group(1)), m.group(2), re.sub(r'\s+', ' ', m.group(3)).strip()
            if level == 1:                              # the RFC's title: it is the note's title,
                started = True                          # and the header above it ends there
                continue
            section = title
            if sid:
                headings[sid] = title
            items.append(('heading', min(level, 6), title))
            continue
        if not line.strip():
            flush()
            continue
        if started and not line.startswith(' ') and _RFC_CODE_START.match(visible(line)) and not in_code:
            flush()
            in_code = True
        if not block and started and len(line) < 70 and '\ue000' not in line and \
                not (in_code and not _RFC_END_HEADING.fullmatch(line.strip())) and \
                (i + 1 == len(lines) or not lines[i + 1].strip() or lines[i + 1] == '\ue030') and \
                (not line.startswith(' ') or _RFC_END_HEADING.fullmatch(line.strip())):
            section = re.sub(r'\s+', ' ', line).strip()   # unnumbered heading: Abstract, Copyright Notice…
            items.append(('heading', 2, section))
            continue
        if not started:
            items.append(('front', '', line))
            continue
        for rid in re.findall('\ue020([^\ue021]+)\ue021', line):
            refs[rid] = section
        block.append(re.sub('\ue020[^\ue021]+\ue021', '', line))
    flush()
    # A grid table cut by a page break: its pieces (no bottom border, no top border) as one block
    grid = lambda l: re.fullmatch(r'\s*\+(?:[-=]+\+)+\s*', visible(l))
    i = 0
    while i < len(items) - 1:
        prev, cur = items[i], items[i + 1]
        if prev[0] == cur[0] == 'block' and grid(prev[2][0]) and not grid(prev[2][-1]) \
                and all(re.match(r'\s*[|+]', visible(l)) for l in cur[2]):
            items[i:i + 2] = [('block', prev[1], prev[2] + cur[2])]   # more pieces may follow
        else:
            i += 1

    # Pass 2: markdown
    out, front = [], [l for kind, _, l in items if kind == 'front']
    if front:
        while front and not front[-1].strip():
            front.pop()
        left, right = [], []                          # the header's two columns: series, number, category…
        for l in front:                               # and authors, organisations, date
            if m := re.fullmatch(r'(\S.*?)?(?:\s{2,}(\S.*))?', visible(l).strip('\n').rstrip()):
                left += [m.group(1)] if m.group(1) else []
                right += [m.group(2)] if m.group(2) else []
        out.append(_rfc_front(left, right))
    last = ''                    # kind of the last output: 'para' and 'item' can continue after a page break
    for kind, section, data in items:
        if kind == 'heading':    # ('heading', level, title)
            if data.lower() == 'table of contents':
                continue         # the note's own Contents links every section
            out.append('#' * section + ' ' + _rfc_md_escape(data))
            last = 'heading'
            continue
        if kind == 'code':
            code_lines, after_break = data
            body = '\n'.join(_rfc_render(l, number, headings, refs, code=True) for l in code_lines)
            if last == 'code':          # code split by blank lines or a page break: one block
                out[-1] = out[-1][:-4] + ('\n' if after_break else '\n\n') + body + '\n```'
            else:
                out.append('```c\n' + body + '\n```')
            last = 'code'
            continue
        if kind != 'block':
            continue
        vis = [visible(l) for l in data]
        indent = min(len(l) - len(l.lstrip()) for l in vis)
        if 'table of contents' in section.lower():
            continue
        if 'address' in section.lower():   # Authors' Addresses: one line per line
            out.append('\n'.join(_rfc_render(l.strip(), number, headings, refs) for l in data))
            last = 'address'
            continue
        art = any(re.search(r'\S {3,}\S|[|+]-{2,}|-{4,}|\|\s', v.strip()) for v in vis)
        short = max(len(v) for v in vis) < 60 and len(vis) > 1
        marker = _RFC_LIST.match(vis[0].lstrip())
        # Formulas: indented lines of assignments and operators that don't end like a sentence
        formula = indent > 3 and not marker and all(
            re.search(r'<-|[=+*/^]|\w\s?\(', v) and not re.search(r'[.!?]["\')]?$', v.strip()) for v in vis)
        if art and (table := _rfc_grid_table(vis)):
            out.append(table)
            last = 'table'
            continue
        abnf = indent > 3 and any(v.lstrip().startswith(';') for v in vis)   # ABNF comments: prose never starts with ;
        if art or formula or abnf or (indent >= 6 and short and not marker):
            body = '\n'.join(_rfc_render(l[min(indent, 3):], number, headings, refs, code=True) for l in data)
            grammar = abnf or any(re.match(r'\s*[A-Za-z][\w-]*\s+=/?\s', v) for v in vis)   # ABNF rules
            if grammar and last == 'grammar':   # a grammar split by blank lines: one block
                out[-1] = out[-1][:-4] + '\n\n' + body + '\n```'
            else:
                out.append('```text\n' + body + '\n```')
            last = 'grammar' if grammar else 'code'
            continue
        joined = re.sub(r'\s+', ' ', ' '.join(l.strip() for l in data))
        depth = max(0, (indent - 3) // 3)
        if last in ('para', 'item') and not marker and re.match(r'[a-z]', joined) \
                and not re.search(r'[.:;!?)"\]]$', out[-1]):   # a sentence cut by a page break
            out[-1] += ' ' + _rfc_render(joined, number, headings, refs)
            continue
        last = 'item' if marker else 'para'
        if marker:   # bullets lose their marker; numbered or labelled items keep their label
            mark = marker.group(1)
            label = '' if mark in ('o', '*', '-', '+') else _rfc_md_escape(mark) + ' '
            out.append('  ' * depth + '- ' + label + _rfc_render(joined[len(mark):].lstrip(), number, headings, refs))
        else:
            out.append(_rfc_render(joined, number, headings, refs))
    return '\n\n'.join(o for o in out if o)


def _rfc_v3_markdown(page, number):
    """Markdown from a newer RFC's HTML (xml2rfc v3), parsed by defuddle after clean-up."""
    page = re.sub(r'<a[^>]*class="[^"]*(?:pilcrow|toplink)[^"]*"[^>]*>.*?</a>', '', page, flags=re.S)   # ¶ and ▲
    page = re.sub(r'<a[^>]*class="[^"]*selfRef[^"]*"[^>]*>(.*?)</a>', r'\1', page, flags=re.S)
    # People's names, dates and the authors' addresses, which defuddle drops as bylines: names and
    # dates as plain text, the addresses section taken out here and added after the body, one line per entry
    page = re.sub(r'<span class="contact-name">(.*?)</span>', lambda m: re.sub(r'\s+', ' ', m.group(1)), page, flags=re.S)
    page = re.sub(r'<time\b[^>]*>(.*?)</time>', r'\1', page, flags=re.S)   # a reference's date, at the end of the page
    clean = lambda t: re.sub(r'\s+', ' ', mdtext.strip_tags(t, ' ')).strip()
    authors = ''
    if m := re.search(r'<section id="[^"]+">\s*<h2 id="name-authors?-address(?:es)?">(.*?)</h2>(.*?)</section>', page, re.S):
        cards = ['\n'.join(_rfc_md_escape(t) for d in re.findall(r'<div\b[^>]*>(.*?)</div>', card, re.S) if (t := clean(d)))
                 for card in re.findall(r'<address\b[^>]*>(.*?)</address>', m.group(2), re.S)]
        authors = f'## {_rfc_md_escape(clean(m.group(1)))}\n\n' + '\n\n'.join(c for c in cards if c)
        page = page[:m.start()] + page[m.end():]
    # Section and reference targets: heading text by id
    headings, refs = {}, {}
    for sec in re.finditer(r'<section id="([^"]+)">\s*<h(\d)[^>]*>(.*?)</h\2>', page, re.S):
        title = re.sub(r'\s+', ' ', mdtext.strip_tags(sec.group(3))).strip()
        headings[sec.group(1)] = title
        if m := re.search(r'id="(name-[^"]+)"', sec.group(0)):
            headings[m.group(1)] = title
    for m in re.finditer(r'<div id="([^"]+)">\s*<section id="([^"]+)">', page):   # a named anchor around a section
        if m.group(2) in headings:
            headings.setdefault(m.group(1), headings[m.group(2)])
    for dl in re.finditer(r'<dl class="references">(.*?)</dl>', page, re.S):
        heads = list(re.finditer(r'<h(\d)[^>]*>(.*?)</h\1>', page[max(0, dl.start() - 3000):dl.start()], re.S))
        if not heads:
            continue
        title = re.sub(r'\s+', ' ', mdtext.strip_tags(heads[-1].group(2))).strip()
        for rid in re.findall(r'<dt id="([^"]+)"', dl.group(1)):
            refs[rid] = title
    # Any other target (a table, figure or paragraph): the section it is in
    starts = [(sec.start(), headings[sec.group(1)]) for sec in re.finditer(r'<section id="([^"]+)">', page)
              if sec.group(1) in headings]
    for tid in re.finditer(r'\bid="([^"]+)"', page):
        if tid.group(1) not in headings and tid.group(1) not in refs and \
                (i := bisect.bisect(starts, (tid.start(), '\uffff'))):
            headings[tid.group(1)] = starts[i - 1][1]
    page = re.sub(r'<a\s[^>]*href="(#[^"]*)"[^>]*>(.*?)</a>',
                  lambda m: '\ue000' + m.group(1) + '\ue001' + mdtext.strip_tags(m.group(2)).strip() + '\ue002',
                  page, flags=re.S)
    # defuddle's clutter filter drops a whole section whose id ("client-share", "shared-secret"),
    # heading ("New Cookie for NTPv4", "Terms and Abbreviations") or text reads like a share
    # button, cookie banner or terms, or that holds an <aside>: ids are dropped (the links are
    # resolved above), headings go in as tokens and come back afterwards, sections are marked as
    # content (its scorer skips those), asides become quotes
    front = _rfc_v3_front(page)                   # the header, the running page header and the title
    page = re.sub(r'<table class="ears">.*?</table>|<dl id="identifiers">.*?</dl>|<h1 id="(?:rfcnum|title)">.*?</h1>',
                  '', page, flags=re.S)
    page = re.sub(r'(<[a-z][a-z0-9]*)\s+id="[^"]*"', r'\1', page)
    heads = []
    def hide(m):                                  # m: opening tag, tag name, inner HTML
        text = re.sub(r'<[^>]+>', '', _LINK.sub(lambda l: l.group(2), m.group(3)))
        heads.append(_rfc_md_escape(text := re.sub(r'\s+', ' ', html.unescape(text)).strip()))
        num = re.match(r'(?:Appendix )?(?:\d+|[A-Z])(?:\.\d+)*\. |', text).group(0)   # keeps the section
        return f'{m.group(1)}\ue003{num}RFC section heading {len(heads) - 1}\ue004</{m.group(2)}>'
    page = re.sub(r'(<(h[1-6])\b[^>]*>)(.*?)</\2>', hide, page, flags=re.S)
    page = page.replace('<section>', '<section class="content">')
    page = re.sub(r'<(/?)aside\b', r'<\1blockquote', page)
    d = parse.fetch_defuddle(_RFC_HTML.format(number), page=page)
    md = d.get('content') or ''
    md = _LINK.sub(lambda m: _rfc_link(m.group(1), m.group(2), number, headings, refs), md)
    md = re.sub('\ue003[^\ue004]*?RFC section heading (\\d+)\ue004', lambda m: heads[int(m.group(1))], md)
    return (front + '\n\n' if front else '') + md.strip() + ('\n\n' + authors if authors else '')


def rfc_markdown(number):
    """An RFC as markdown with its links (headings, paragraphs, lists, figures as text blocks,
    links to other RFCs, sections and references), or None when the HTML can't be converted."""
    if (program := compiled.program()) and (answer := compiled.call(program, 'rfc', number=number)):
        return answer['markdown']   # defuddle-web: the same, in Rust
    page, _ = ladder.fetch_page(_RFC_HTML.format(number), max_time=30)
    try:
        if re.search(r'<section id="section-1"', page):
            md = _rfc_v3_markdown(page, number)
        elif '<pre' in page:
            md = _rfc_text_markdown(page, number)
        else:
            return None
    except Exception:
        return None
    return md if len(md.split()) >= 300 else None

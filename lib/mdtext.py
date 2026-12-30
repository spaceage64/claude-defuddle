"""HTML to Markdown for bits of text, and Markdown tables."""

import functools, html, itertools, re
from lib import notes


_HTML_TAG = re.compile(r'</?[a-zA-Z!][^<>]*>')
_AUTOLINK = re.compile(r'<(?:https?|ftp)://[^\s<>]+>|<mailto:[^\s<>]+>')


def strip_tags(text, sep=''):
    """text without its HTML tags (each replaced by sep), entities unescaped."""
    return html.unescape(re.sub(r'<[^>]+>', sep, text))


def _strip_html_preserve_math(text):
    """Strip HTML tags while leaving $...$ and $$...$$ content, code blocks and `inline code` untouched
    (#include <mpfr.h>, vector<int> are code, not tags)."""
    result = []
    i = 0
    while i < len(text):
        # Preserve ``` code blocks (to the closing fence line) and `inline code`
        if text.startswith('```', i) and (i == 0 or text[i - 1] == '\n'):
            close = text.find('\n```', i + 3)
            end = text.find('\n', close + 4) if close != -1 else -1
            end = len(text) if end == -1 else end
            result.append(text[i:end])
            i = end
        elif text[i] == '`' and (end := text.find('`', i + 1)) != -1 and '\n' not in text[i:end]:
            result.append(text[i:end + 1])
            i = end + 1
        # Preserve $$...$$
        elif text[i:i+2] == '$$':
            end = text.find('$$', i + 2)
            if end == -1:
                result.append(text[i:])
                break
            result.append(text[i:end + 2])
            i = end + 2
        # Preserve $...$
        elif text[i] == '$':
            end = text.find('$', i + 1)
            if end == -1:
                result.append(text[i:])
                break
            result.append(text[i:end + 1])
            i = end + 1
        # Keep autolinks (pandoc writes \url{…} as <http://…>)
        elif text[i] == '<' and (link := _AUTOLINK.match(text, i)):
            result.append(link.group())
            i = link.end()
        # Strip HTML tags (a real tag only: "<90% error ... >1000" is text)
        elif text[i] == '<' and (tag := _HTML_TAG.match(text, i)):
            i = tag.end()
        else:
            result.append(text[i])
            i += 1
    return ''.join(result)

# Text Obsidian shows as is: frontmatter, code, math, autolinks, escaped '\<', HTML tables and <pre> blocks
# (markdown inside an HTML block isn't rendered, and tables with merged cells have no markdown form)
_MD_KEEP = re.compile(r'\A---\n[\s\S]*?\n---\n|^(```|~~~)[^\n]*\n[\s\S]*?^\1[ \t]*$|`[^`\n]+`|\$\$[\s\S]*?\$\$'
                      r'|\$[^$\n]+\$|<(?:https?|ftp)://[^\s<>]+>|<mailto:[^\s<>]+>|\\<'
                      r'|<table\b[\s\S]*?</table>|<pre\b[\s\S]*?</pre>', re.M | re.I)
_SPAN = r'((?:(?!\n\s*\n)[\s\S])*?)'    # tag content: within one paragraph
_INLINE_MD = [(re.compile(rf'<(b|strong)\b[^>]*>{_SPAN}</\1>', re.I), '**'),
              (re.compile(rf'<(i|em|cite)\b[^>]*>{_SPAN}</\1>', re.I), '*'),
              (re.compile(rf'<(del|s|strike)\b[^>]*>{_SPAN}</\1>', re.I), '~~'),
              (re.compile(rf'<(mark)\b[^>]*>{_SPAN}</\1>', re.I), '==')]
# Tags markdown has no form for: kept as HTML (Obsidian renders them)
_HTML_KEEP = {'br', 'sup', 'sub', 'u', 'ins', 'kbd', 'code', 'img', 'video', 'audio', 'iframe', 'source', 'details',
              'summary', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'col', 'colgroup', 'caption',
              'abbr', 'q', 'figure', 'figcaption', 'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'blockquote', 'pre', 'hr'}
# Tags without meaning in a note: dropped, their text kept
_HTML_DROP = {'span', 'small', 'big', 'font', 'div', 'center', 'section', 'article', 'header', 'footer', 'main',
              'nav', 'aside', 'tt', 'var', 'wbr', 'nobr', 'tabs',
              'form', 'input', 'button', 'select', 'option', 'textarea', 'label',   # a page's form fields
              'p', 'a', 'b', 'strong', 'i', 'em', 'cite', 'del', 's', 'strike', 'mark',   # left unpaired
              'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}


def _md_wrap(inner, mark):
    """inner wrapped in mark (**, *, ~~, ==), with edge spaces moved outside: '<b>Note: </b>' → '**Note:** '."""
    core = inner.strip()
    if not core:
        return inner
    lead, trail = inner[:len(inner) - len(inner.lstrip())], inner[len(inner.rstrip()):]
    if mark[0] == '*':    # a '*' at the edge would merge with the mark: '<b>*</b>' → '**\***'
        core = re.sub(r'^\*|(?<!\\)\*$', r'\\*', core)
    if core.endswith('\\') and not core.endswith('\\\\'):
        core += '\\'     # a backslash at the end would escape the mark: '<b>\</b>' → '**\\**'
    return f'{lead}{mark}{core}{mark}{trail}'


def _md_code(inner, in_table):
    text = strip_tags(inner)
    tick = '``' if '`' in text else '`'
    pad = ' ' if tick == '``' else ''
    if in_table and '|' in text:     # Obsidian shows '\|' inside code in a table: only HTML can write it
        return '<code>' + html.escape(text).replace('|', '&#124;') + '</code>'
    return f'{tick}{pad}{text}{pad}{tick}'


def _md_link(m):
    href, text = html.unescape(m.group(1) or ''), m.group(2)
    if not text.strip():
        return ''
    if not re.match(r'(?:https?|ftp|mailto):', href):    # '#', relative and script links don't work in a note
        return text
    return f'[{text}]({href.replace(" ", "%20").replace(")", "%29")})'


def _md_unknown_tag(m):
    """A tag no browser knows (<figi>, <recur>, <space>): Obsidian would hide it and the text after it,
    so it is escaped. Docusaurus <TabItem label="Python"> becomes a bold label, <Tabs> goes."""
    name = m.group(2).lower()
    if name in _HTML_KEEP:
        return m.group()
    if name in _HTML_DROP:
        return ''
    if name == 'tabitem':
        label = re.search(r'\blabel="([^"]*)"', m.group())
        return f'**{label.group(1)}**' if label and not m.group(1) else ''
    return '\\' + m.group()


def _html_to_md_text(text, in_table):
    if in_table:    # paragraphs and list items in a cell: one line each
        text = re.sub(r'(?<=\S)\s*</p>\s*<p\b[^>]*>\s*(?=\S)', '<br>', text, flags=re.I)
        text = re.sub(r'\s*<li\b[^>]*>\s*', '<br>• ', text, flags=re.I)
        text = re.sub(r'\s*</li>\s*|\s*</?[uo]l\b[^>]*>\s*(?=\S)', ' ', text, flags=re.I)
        text = re.sub(r'\s*</?[uo]l\b[^>]*>', '', text, flags=re.I)
        text = re.sub(r'(?:\s*<br\s*/?>\s*){2,}', '<br>', text, flags=re.I)     # no empty lines in a cell
        text = re.sub(r' +(?=<br>)|(?<=<br>) +', '', text)
        text = re.sub(r'(?<=\|)\s*<br>(?=•)', ' ', text)     # a cell that starts with its list
    for _ in range(4):    # nested tags (<em><strong>…</strong></em>) take a round each
        before = text
        text = re.sub(r'<code\b[^>]*>((?:(?!&#124;)[^\n])*?)</code>', lambda m: _md_code(m.group(1), in_table), text, flags=re.I)
        for rx, mark in _INLINE_MD:
            text = rx.sub(lambda m: _md_wrap(m.group(2), mark), text)
        text = re.sub(rf'<a\b[^>]*?(?:\bhref="([^"]*)"[^>]*)?>{_SPAN}</a>', _md_link, text, flags=re.I)
        if text == before:
            break
    return re.sub(r'<(/?)([a-zA-Z][\w-]*)\b[^<>\n]*>', _md_unknown_tag, text)


def markdown_for_html(note):
    """HTML that markdown can write as markdown: <b>/<strong> → **, <i>/<em> → *, <code> → `…`, <a href> →
    [text](url), <del> → ~~, <mark> → ==, <hN> lines → headings, <p> lines → paragraphs; wrappers such as
    <span> and <small> dropped; unknown tags escaped; HTML tables → markdown tables. Leaves code, math,
    tables inside a table and tags without a markdown form (<sup>, <sub>, <u>, <br> in table cells) as they are."""
    # A tag around a lone backslash ('<b>\\</b>' in an ASCII table) would read as an escaped '<'
    note = re.sub(r'<(b|strong|i|em|code)>\\</\1>', lambda m: '`\\`' if m.group(1) == 'code' else '**\\\\**', note)
    note = ''.join(part if part.startswith(('```', '~~~')) else fold_spilled_rows(fix_nested_tables(part))
                   for part in re.split(r'(?ms)(^(?:```|~~~)[^\n]*\n.*?^(?:```|~~~)[ \t]*$)', note))
    out, pos = [], 0
    for keep in _MD_KEEP.finditer(note):
        out.append(_html_to_md_part(note[pos:keep.start()]))
        block = keep.group()
        if block[:6].lower() == '<table' and not note[note.rfind('\n', 0, keep.start()) + 1:keep.start()].strip():
            block = _html_table_to_md(block)
        out.append(block)
        pos = keep.end()
    out.append(_html_to_md_part(note[pos:]))
    return ''.join(out)


_CONTENTS_HEADING = re.compile(r'^(#{1,6})[ \t]+\**[ \t]*(table[ \t]+of[ \t]+contents|contents|list[ \t]+of[ \t]+(?:tables|figures))'
                               r'[ \t]*\**[ \t]*$', re.I | re.M)
_DOT_LEADER = re.compile(r'(?:\.[ \t]?){4,}|…{2,}')
_PAGE_NUMBER = re.compile(r'\d{1,4}|[ivxlc]{1,7}|inside (?:front|back) cover', re.I)


def _contents_entry(line):
    """True for a line of a printed table of contents: a dot leader, or a table row ending in a page number."""
    line = line.strip().lstrip('>').strip()
    if _DOT_LEADER.search(line):
        return True
    if line.startswith('|'):
        cells = [re.sub(r'[*\s.]+$|^[*\s]+', '', c) for c in _md_cells(line)]
        cells = [c for c in cells if c]
        # the page number in its own cell, or glued on ('Text Editor .<br>56')
        return bool(cells) and bool(_PAGE_NUMBER.fullmatch(cells[-1]) or re.search(r'(?:\s\.|<br>)\s*\d{1,4}$', cells[-1]))
    return False


def drop_printed_contents(md):
    """Remove the document's printed table of contents (and lists of tables and figures): the note has its
    own Index. A section under a Contents heading goes when most of its lines are entries (a page number
    or dot leader) and none links into the note (a contents someone made by hand stays); a table without
    such a heading only when most of its rows have dot leaders. The Index loses its link to the heading."""
    gone = []

    def section(m):
        """The contents right under the heading: its table (or run of dot-leader lines), not what follows."""
        body = m.group(3)
        if '[[' in body:
            return m.group()
        lines = body.split('\n')
        k = 0
        while k < len(lines) and re.fullmatch(r'\s*(?:---|\**page\**)?\s*', lines[k], re.I):
            k += 1
        def block(start):
            """The table or entry lines from start, and whether they read as contents."""
            end = start
            while end < len(lines) and lines[end].strip() and (lines[end].lstrip().startswith('|') or _contents_entry(lines[end])):
                end += 1
            rows = [l for l in lines[start:end] if not re.fullmatch(r'\s*\|[\s|:-]*', l)]
            return end, rows, bool(rows) and sum(map(_contents_entry, rows)) >= 0.7 * len(rows)
        end, entries, is_contents = block(k)
        if entries and not is_contents:
            return m.group()
        while entries:                             # more pieces after a page break
            nxt = end
            while nxt < len(lines) and not lines[nxt].strip():
                nxt += 1
            more_end, more, more_contents = block(nxt)
            if not (more and more_contents):
                break
            end = more_end
        if not entries and ''.join(lines[k:]).strip():
            return m.group()                       # a heading named Contents over other text
        gone.append(m.group(1).lstrip('#').strip(' \t*'))
        return '\n'.join(lines[end:]).lstrip('\n')
    md = re.sub(r'^((#{1,6})[ \t]+.*)\n([\s\S]*?)(?=^#{1,6}[ \t]|\Z)',
                lambda m: section(m) if _CONTENTS_HEADING.fullmatch(m.group(1)) else m.group(), md, flags=re.M)

    def table(m):
        rows = [l for l in m.group().split('\n') if not re.fullmatch(r'\s*\|[\s|:-]*', l)]
        dotted = sum(bool(_DOT_LEADER.search(r)) for r in rows)
        return '' if len(rows) >= 3 and '[[' not in m.group() and dotted >= 0.7 * len(rows) else m.group()
    md = re.sub(r'(?m)^[ \t]*\|.*(?:\n[ \t]*\|.*)*\n?', table, md)
    for title in gone:     # its line in the Index callout
        md = re.sub(rf'^>?[ \t]*-[ \t]+\[\[#\**{re.escape(notes.clean_heading_text(title))}\**(?:\|[^\]]*)?\]\][ \t]*\n', '', md, flags=re.M | re.I)
    return md


_TABLE_IN_CELL = re.compile(r'<table\b[\s\S]*?</table>', re.I)


def _md_cells(row):
    """A markdown table row's cells (the outer pipes left out; '\\|' stays inside its cell)."""
    return [c.strip() for c in re.split(r'(?<!\\)\|', row.strip().strip('|'))]


def _plain(text):
    return re.sub(r'\W+', '', re.sub(r'<[^>]+>|\*+', '', text)).lower()


def fix_nested_tables(md):
    """Tables inside a markdown table cell (marker writes a field's code list so). Marker writes each one
    three times: as HTML in the cell, as extra cells after it, and as loose rows below. It becomes lines in
    the cell ('**A** – No change…'), the copies are removed and so are the columns only they used. A table
    inside such a table becomes lines first; stray table tags left by a broken conversion are dropped."""
    lines, out, i = md.split('\n'), [], 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not (line.lstrip().startswith('|') and _TABLE_IN_CELL.search(line)):
            out.append(line)
            continue
        while (deep := re.search(r'(<table\b[^>]*>(?:(?!</?table\b)[\s\S])*)(<table\b(?:(?!<table\b)[\s\S])*?</table>)', line, re.I)):
            rows = _html_table_rows(deep.group(2))
            line = line[:deep.start(2)] + '<br>'.join(' – '.join(c for c in r if c) for r in rows) + line[deep.end(2):]
        copies = []
        while (table := _TABLE_IN_CELL.search(line)):
            line, rows = _list_table_in_row(line, table)
            copies += [[_plain(c) for c in r if _plain(c)] for r in rows]
        line = re.sub(r'</t[dh]>\s*</tr>\s*<tr\b[^>]*>\s*<t[dh]\b[^>]*>', '<br>', line, flags=re.I)
        line = re.sub(r'</?(?:table|thead|tbody|tr|td|th)\b[^>]*>', '', line, flags=re.I)
        out.append('\ue011' + line)     # marks the table for _trim_table_columns
        # the copies as loose rows below
        while i < len(lines) and lines[i].lstrip().startswith('|') and copies:
            if [_plain(c) for c in _md_cells(lines[i]) if _plain(c)] != copies[0]:
                break
            copies.pop(0)
            i += 1
    md = '\n'.join(out)
    return _trim_table_columns(md).replace('\ue011', '') if '\ue011' in md else md


def _html_table_rows(table):
    rows = [[_html_cell_to_md(c.group(2)) for c in re.finditer(r'<(t[hd])\b[^>]*>([\s\S]*?)</\1>', tr.group(1), re.I)]
            for tr in re.finditer(r'<tr\b[^>]*>([\s\S]*?)</tr>', table, re.I)]
    return [r for r in rows if any(r)]


def _listed_rows(rows, header):
    """A small table as lines for one cell: '*Code – Value*', then '**A** – No change…'."""
    lines = [f'*{" – ".join(c for c in rows[0] if c)}*'] if header and rows else []
    for r in rows[1:] if header else rows:
        cells = [c for c in r if c]
        key = cells[0] if re.fullmatch(r'\*\*[^*]+\*\*', cells[0]) else f'**{cells[0]}**'   # already bold or not
        lines.append(f'{key} – ' + ' – '.join(cells[1:]) if len(cells) > 1 else ''.join(cells))
    return '<br>'.join(lines)


def fold_spilled_rows(md):
    """A field's code list that marker spilled into extra cells of the row (wider than the table's header),
    with the same list again as loose rows below: the list goes into the row's last column as lines and
    the loose rows go. Only when the rows below confirm it, so a table whose header is just short stays."""
    def table(m):
        lines = m.group().split('\n')
        head = _md_cells(lines[0])
        width = max((n for n, c in enumerate(head) if c), default=0) + 1     # its named columns
        out, i = [], 0
        while i < len(lines):
            cells = _md_cells(lines[i])
            extra = [c for c in cells[width:] if c]
            if i >= 2 and not any(cells):          # an empty row (a two-column page joined into one table)
                i += 1
                continue
            if (len(extra) >= 2 and i >= 2 and '<br>**' in cells[width - 1]
                    and all(_plain(c) in _plain(cells[width - 1]) for c in extra)):
                out.append('\ue011| ' + ' | '.join(cells[:width]) + ' |')     # a copy of the list the cell has
                i += 1
                continue
            if i < 2 or not extra:
                out.append(lines[i])
                i += 1
                continue
            below = [[c for c in _md_cells(l) if c] for l in lines[i + 1:]]
            w = len(below[0]) if below and below[0] else 0
            chunks = [extra[k:k + w] for k in range(0, len(extra), w)] if w else []
            n = 0
            while n < len(chunks) and n < len(below) and [_plain(c) for c in below[n]] == [_plain(c) for c in chunks[n]]:
                n += 1
            if not chunks or n < min(2, len(chunks)):
                out.append(lines[i])
                i += 1
                continue
            last = cells[width - 1]
            listed = _listed_rows(chunks, True)
            cells = cells[:width - 1] + ['<br>'.join(p for p in (re.sub(r'(?:<br>)+$', '', last), listed) if p)]
            out.append('\ue011| ' + ' | '.join(cells) + ' |')
            i += 1 + n
        return '\n'.join(out)
    md = re.sub(r'(?m)^\|.*(?:\n\|.*)*', table, md)
    return _compact_tables(_stacked_headers(_trim_table_columns(md, every=True).replace('\ue011', '')))


def _list_table_in_row(line, table):
    """The row with this table written as lines in its cell and the copy in the cells after it removed."""
    rows = _html_table_rows(table.group())
    listed = _listed_rows(rows, '<th' in table.group().lower())
    placeholder = '\ue010'
    cells = _md_cells(line[:table.start()] + placeholder + line[table.end():])
    k = next(n for n, c in enumerate(cells) if placeholder in c)
    before, after = cells[k].split(placeholder, 1)
    cells[k] = '<br>'.join(p for p in (_html_cell_to_md(before), listed, _html_cell_to_md(after)) if p)
    flat = [_plain(c) for r in rows for c in r if _plain(c)]
    j = k + 1
    while flat and j < len(cells) and (_plain(cells[j]) == flat[0] or not cells[j]):
        if cells[j]:
            flat.pop(0)
        j += 1
    if not flat:
        cells = cells[:k + 1] + cells[j:]
    return '| ' + ' | '.join(cells) + ' |', rows


def _stacked_headers(md):
    """A table whose header marker wrote over several rows: a group header ('TTE Field', '', 'Sales Condition
    Field', '') with the column names in the rows under it. Only rows that start empty, hold short labels and
    fill header cells that were empty count as header rows; they are joined per column ('TTE Field /
    611 Exemption / Level 1'), a group label only in the column marker put it in. Separator lines anywhere else than under the header go (they show as dashes)."""
    def table(m):
        lines = m.group().split('\n')
        sep = lambda l: all(re.fullmatch(r':?-{3,}:?', c) for c in _md_cells(l) if c) and '-' in l
        if len(lines) < 3 or not sep(lines[1]):
            return m.group()
        lines = lines[:2] + [l for l in lines[2:] if not sep(l)]
        head = _md_cells(lines[0])
        gaps = {n for n, c in enumerate(head) if not c and any(head[:n])}
        stacked, k = [], 2
        while k < len(lines) and gaps:
            cells = _md_cells(lines[k])
            filled = {n for n, c in enumerate(cells) if c}
            words = [c for c in cells if c and re.search(r'[A-Za-z]{3,}', re.sub(r'\$[^$]*\$', '', c))]
            if (cells[0] or not filled & gaps or any(len(c) > 40 or '<br>' in c for c in cells)
                    or len(words) * 2 < len(filled)                    # labels, not numbers or formulas
                    or any(re.match(r'\*\*[^*]{1,4}\*\*(?:\s|$)', c) for c in cells)):   # a bold code is data
                break
            stacked.append(cells)
            k += 1
        if not stacked:
            return '\n'.join(lines)
        width = max(len(head), *(len(r) for r in stacked))
        names = []                # a group label stays where marker put it: it centres it, so its span is unknown
        for n in range(width):
            label = head[n] if n < len(head) else ''
            below = [r[n] for r in stacked if n < len(r) and r[n]]
            names.append(' / '.join(dict.fromkeys(p for p in [label] + below if p)))
        sep_row = '| ' + ' | '.join(['---'] * width) + ' |'
        return '\n'.join(['| ' + ' | '.join(names) + ' |', sep_row] + lines[k:])
    return re.sub(r'(?m)^\|.*(?:\n\|.*)*', table, md)


def _compact_tables(md):
    """A table padded with long runs of spaces (one long cell pads the whole column) without its padding."""
    def table(m):
        if not re.search(r' {10,}\||-{12,}', m.group()):
            return m.group()
        out = []
        for line in m.group().split('\n'):
            cells = _md_cells(line)
            if all(re.fullmatch(r':?-+:?', c) for c in cells if c):
                cells = [(':' if c.startswith(':') else '') + '---' + (':' if c.endswith(':') and len(c) > 1 else '') for c in cells]
            out.append('| ' + ' | '.join(cells) + ' |')
        return '\n'.join(out)
    return re.sub(r'(?m)^\|.*(?:\n\|.*)*', table, md)


def _trim_table_columns(md, every=False):
    """Drop the columns no row uses: in the tables fix_nested_tables marked, or (every) in any table with
    a separator row, where marker left a header of empty columns."""
    def table(m):
        if '\ue011' not in m.group() and not (every and re.search(r'(?m)^\ue011?\|\s*:?-{3,}', m.group())):
            return m.group()
        rows = [_md_cells(l.replace('\ue011', '')) for l in m.group().split('\n')]
        sep = [n for n, r in enumerate(rows) if all(re.fullmatch(r':?-{3,}:?', c) for c in r if c)]
        used = max((max((n for n, c in enumerate(r) if c), default=0) for k, r in enumerate(rows) if k not in sep), default=0) + 1
        if all(len(r) <= used for r in rows):
            return m.group()
        if '\ue011' not in m.group() and len(rows[0]) - used < 2:    # not marker's run of empty columns
            return m.group()
        return '\n'.join('| ' + ' | '.join((r + [''] * used)[:used]) + ' |' for r in rows)
    return re.sub(r'(?m)^\ue011?\|.*(?:\n\ue011?\|.*)*', table, md)


def _html_cell_to_md(inner):
    """A table cell's HTML as one line of markdown: paragraphs and list items split by <br>."""
    inner = re.sub(r'</p>\s*<p\b[^>]*>|<br\s*/?>|</li>\s*', '<br>', inner, flags=re.I)
    inner = re.sub(r'<li\b[^>]*>', '• ', inner, flags=re.I)
    inner = re.sub(r'</?(?:p|ul|ol)\b[^>]*>', '', inner, flags=re.I)
    inner = _html_to_md_text(re.sub(r'\s+', ' ', inner), True)
    inner = re.sub(r'(?<!\\)\|', r'\\|', inner)
    return re.sub(r'^(?:\s*<br>)+|(?:<br>\s*)+$', '', inner).strip()


def _html_table_to_md(table):
    """An HTML table as a markdown table. Merged cells are split: the text stays in the first cell, the
    cells it covered are empty; header rows are joined per column ('Examples / Foreground'). A table
    holding another table stays HTML; an empty one is dropped."""
    if table.lower().count('<table') > 1:
        return table
    grid, head, carry = [], 0, {}     # carry: column → rows the cell above still covers
    for tr in re.finditer(r'<tr\b[^>]*>([\s\S]*?)</tr>', table, re.I):
        row, col = [], 0
        cells = list(re.finditer(r'<(t[hd])\b([^>]*)>([\s\S]*?)</\1>', tr.group(1), re.I))
        for cell in cells + [None]:
            while carry.get(col, 0):
                row.append(('', True))
                carry[col] -= 1
                col += 1
            if cell is None:
                break
            span = lambda name: int(m.group(1)) if (m := re.search(rf'{name}="?(\d+)', cell.group(2), re.I)) else 1
            text = _html_cell_to_md(cell.group(3))
            is_th = cell.group(1).lower() == 'th'
            for k in range(span('colspan')):
                row.append((text if k == 0 or (is_th and not grid) else '', is_th))   # a header over columns names each
                if span('rowspan') > 1:
                    carry[col] = span('rowspan') - 1
                col += 1
        if head == len(grid) and row and all(is_th for _, is_th in row) and ('<thead' in table.lower() or not grid):
            head += 1
        grid.append([text for text, _ in row])
    grid = [row for row in grid if any(row)]
    if not grid:
        return ''
    width = max(map(len, grid))
    grid = [row + [''] * (width - len(row)) for row in grid]
    head = max(1, min(head, len(grid) - 1) if len(grid) > 1 else 1)
    header = [' / '.join(dict.fromkeys(row[c] for row in grid[:head] if row[c])) for c in range(width)]
    lines = [header, ['---'] * width] + grid[head:]
    return '\n'.join('| ' + ' | '.join(row) + ' |' for row in lines)


def _md_callout(m):
    """<Callout dataType="warning">…</Callout> (Notion, ReadMe) as an Obsidian callout."""
    kind = re.search(r'(?:dataType|type|theme)\W+(\w+)', m.group(1))
    kind = kind.group(1).lower() if kind and kind.group(1).lower() != 'default' else 'note'
    body = re.sub(r'\n{3,}', '\n\n', m.group(2).strip())
    return f'> [!{kind}]\n' + '\n'.join(f'> {line}'.rstrip() for line in body.split('\n'))


def _html_to_md_part(text):
    text = re.sub(r'^([ \t]*)<h([1-6])\b[^>]*>(.*?)</h\2>[ \t]*$', lambda m: f'{m.group(1)}{"#" * int(m.group(2))} {m.group(3).strip()}',
                  text, flags=re.M | re.I)
    text = re.sub(r'^[ \t]*<p\b[^>]*>(.*?)</p>[ \t]*$', r'\1\n', text, flags=re.M | re.I)
    text = re.sub(r'^[ \t]*<Callout\b([^>]*)>\s*\n([\s\S]*?)\n[ \t]*</Callout>[ \t]*$', _md_callout, text, flags=re.M)
    # markdown table rows on their own ('|' in code must be escaped there), other text in runs
    runs = itertools.groupby(text.splitlines(keepends=True), key=lambda line: line.lstrip(' >').startswith('|'))
    return ''.join(_html_to_md_text(''.join(lines), in_table) for in_table, lines in runs)


def grid_table(lines, wrapped=False, escape=None):
    """A +---+ grid table as a markdown table, or None when it isn't one, has one column or has cells
    merged across columns. Two kinds:
    - drawn in text, as in RFCs (wrapped=False): each line is a row, a line with an empty first cell
      continues the row above, and the header is the part above the first inner border, its lines
      joined (else line one); rows drawn a bit off are split on '|'
    - pandoc's grid tables (wrapped=True): the lines between two borders are one row with wrapped
      cells, the header ends at the '+===+' line, which also gives the alignment, and a cell merged
      across rows (a partial border '|    +----+', most columns split) stays in its first row, the rows
      below empty; a border through a few columns only ('+----+    |') joins their lines into one row
    Empty rows are dropped; escape(cell) prepares the text of a cell (RFC prose needs its markdown
    characters escaped)."""
    indent = min(len(l) - len(l.lstrip()) for l in lines)
    lines = [l[indent:].rstrip() for l in lines]
    full = re.compile(r'\+(?:[-=:]+\+)+')
    if not (full.fullmatch(lines[0]) and full.fullmatch(lines[-1])):
        return None
    cols = [i for i, c in enumerate(lines[0]) if c == '+']
    if len(cols) < 3:
        return None            # one column: a box with text laid out inside, not a table
    sections, cells, head_end, align = [], [], None, None   # the lines between borders, as cells
    for l in lines[1:]:
        split = wrapped and not full.fullmatch(l) and '-' in l and re.fullmatch(r'[+|][-=: +|]*', l)
        if split:              # a border through some columns only: the others span both rows
            if [i for i, c in enumerate(l) if c in '+|'] != cols:
                return None
            segments = [l[a + 1:b] for a, b in zip(cols, cols[1:])]
            if sum('-' in g for g in segments) * 2 < len(segments):
                continue       # most columns go on: one row, its split cells joined (a two-line header)
        if full.fullmatch(l) or split:
            if [i for i, c in enumerate(l) if c in '+|'] != cols:
                return None
            sections.append(cells)
            cells = []
            if '=' in l:       # pandoc's header separator: alignment per column
                head_end = len(sections)
                align = [(':' if l[a + 1] == ':' else '') + '---' + (':' if l[b - 1] == ':' else '')
                         for a, b in zip(cols, cols[1:])]
        elif len(l) == cols[-1] + 1 and all(l[i] == '|' for i in cols):
            cells.append([re.sub(r'\s+', ' ', l[a + 1:b]).strip() for a, b in zip(cols, cols[1:])])
        elif not wrapped and l.startswith('|') and l.endswith('|') and l.count('|') == len(cols):
            cells.append([re.sub(r'\s+', ' ', c).strip() for c in l[1:-1].split('|')])   # a row drawn a bit off
        else:
            return None        # a cell spanning columns
    join = lambda a, b: [x + y if re.search(r'\w-$', x) and y else f'{x} {y}'.strip()   # "client-" "formatted"
                         for x, y in zip(a, b)]
    def rows(section):         # the rows of a section, its lines joined as each kind needs
        section = [c for c in section if any(c)]
        if wrapped:
            return [functools.reduce(join, section)] if section else []
        out = []
        for c in section:
            out = out[:-1] + [join(out[-1], c)] if out and not c[0] else out + [c]
        return out
    if head_end is None and not wrapped:
        sections = [sec for sec in sections if any(any(c) for c in sec)]
        head_end = 1 if len(sections) > 1 else None
        if head_end:           # RFC header lines are joined, also when the first cell is empty
            sections[0] = [functools.reduce(join, [c for c in sections[0] if any(c)])]
    head = [r for sec in sections[:head_end or 0] for r in rows(sec)]
    body = [r for sec in sections[head_end or 0:] for r in rows(sec)]
    head = functools.reduce(join, head) if head else (body.pop(0) if body else None)
    if head is None:
        return None
    esc = escape or (lambda c: c)
    row = lambda cells: '| ' + ' | '.join(esc(c).replace('|', '\\|') for c in cells) + ' |'
    return '\n'.join([row(head), '|' + '|'.join(align or ['---'] * len(head)) + '|'] + [row(r) for r in body])

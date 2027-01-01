"""Note text: frontmatter, headings and contents, titles, printing and saving notes."""

import base64, html, os, re, sys
from urllib.parse import urlparse
from lib.config import ENABLE_IMAGES
from lib import files, mdtext, pdf_clean, vault
from lib.web import compiled, page_images


def yaml_str(s):
    return '"' + str(s).replace('\\', '\\\\').replace('"', '\\"') + '"'


def md_title(title):
    """A page title as heading text: escape _ and * so Obsidian doesn't read them as emphasis."""
    return re.sub(r'(?<!\\)([_*])', r'\\\1', str(title))


def frontmatter_field(key, value, quote=True):
    if value is None or value == '':
        return None
    val = yaml_str(value) if quote else str(value)
    return f'{key}: {val}'


def frontmatter_url(*urls):
    """url is always a YAML list (one or more sources), so the property has one type vault-wide."""
    urls = [u for u in urls if u]
    return ('url:\n' + '\n'.join(f'  - {yaml_str(u)}' for u in urls)) if urls else None


# Frontmatter 'method' says where the content came from, not which internal fetch route was used
_METHOD_LABELS = {'native': 'web', 'native-md': 'web', 'native-page': 'web', 'browser': 'web', 'chrome': 'web',
                  'contact': 'web', 'google': 'web', 'saved': 'web', 'cache': 'web', 'safari': 'web',
                  'wayback': 'archive', 'archive-is': 'archive', 'common-crawl': 'archive', 'arquivo': 'archive'}


def method_field(method):
    """'method: defuddle-…' frontmatter line: web, archive, youtube, podcast, arxiv, marker or datalab."""
    return frontmatter_field('method', f'defuddle-{_METHOD_LABELS.get(method, method)}') if method else None


def description_md(text):
    """A podcast episode's HTML description as Markdown: paragraphs, lists, links."""
    text = re.sub(r'\s*<br\s*/?>\s*', '\n', text)

    def link(m):
        # spaces and line breaks at the ends of a link's text go outside it ('<a …>Instagram<br /></a>'),
        # a link without text is dropped
        t = m.group(2)
        lead, trail, inner = t[:len(t) - len(t.lstrip())], t[len(t.rstrip()):], t.strip()
        return lead + (f'[{inner}]({html.unescape(m.group(1))})' if inner else '') + trail

    text = re.sub(r'<a\b[^>]*href="([^"]*)"[^>]*>(.*?)</a>', link, text, flags=re.S)

    def items(m):
        mark = iter(f'{n}.' for n in range(1, 1000)) if m.group(1) == 'ol' else None
        lis = re.findall(r'<li\b[^>]*>(.*?)</li>', m.group(2), re.S)
        return '\n\n' + '\n'.join(f'{next(mark) if mark else "-"} {li.strip()}' for li in lis) + '\n\n'

    text = re.sub(r'<(ol|ul)\b[^>]*>(.*?)</\1>', items, text, flags=re.S)
    text = re.sub(r'</?p\b[^>]*>', '\n\n', text)
    text = html.unescape(re.sub(r'<[^>]+>', '', text)).replace('\xa0', ' ')
    text = '\n'.join(line.strip() for line in text.split('\n'))
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def build_frontmatter(created, tags, extra_fields):
    """Build a YAML frontmatter block from common fields plus source-specific extras.

    extra_fields is a list of pre-formatted YAML lines (or None to skip).
    """
    fields = ['---'] + (['tags:'] + [f'  - {t}' for t in tags] if tags else [])
    if created:
        fields.append(f'created: {created}')
    for line in [x for x in extra_fields if x is not None]:
        fields.append(line)
    fields.append('---')
    return '\n'.join(fields)


_TEX_SYMBOLS = {
    'geq': '≥', 'ge': '≥', 'leq': '≤', 'le': '≤', 'neq': '≠', 'ne': '≠', 'approx': '≈', 'sim': '~',
    'times': '×', 'cdot': '·', 'pm': '±', 'infty': '∞', 'to': '→', 'rightarrow': '→', 'leftarrow': '←',
    'in': '∈', 'notin': '∉', 'subset': '⊂', 'subseteq': '⊆', 'cup': '∪', 'cap': '∩', 'partial': '∂',
    'nabla': '∇', 'sum': 'Σ', 'prod': 'Π', 'int': '∫', 'sqrt': '√', 'ell': 'ℓ',
    'alpha': 'α', 'beta': 'β', 'gamma': 'γ', 'delta': 'δ', 'epsilon': 'ε', 'varepsilon': 'ε', 'zeta': 'ζ',
    'eta': 'η', 'theta': 'θ', 'vartheta': 'ϑ', 'iota': 'ι', 'kappa': 'κ', 'lambda': 'λ', 'mu': 'μ', 'nu': 'ν',
    'xi': 'ξ', 'pi': 'π', 'rho': 'ρ', 'sigma': 'σ', 'tau': 'τ', 'upsilon': 'υ', 'phi': 'φ', 'varphi': 'φ',
    'chi': 'χ', 'psi': 'ψ', 'omega': 'ω', 'Gamma': 'Γ', 'Delta': 'Δ', 'Theta': 'Θ', 'Lambda': 'Λ', 'Xi': 'Ξ',
    'Pi': 'Π', 'Sigma': 'Σ', 'Phi': 'Φ', 'Psi': 'Ψ', 'Omega': 'Ω',
}


def _heading_display(title):
    """Return a plain-text display string for a heading that may contain LaTeX or markdown.

    Used to produce readable [[#anchor|display]] wikilinks for math headings.
    Strips paired bold/italic markers (**text** and *text*, no spaces inside),
    LaTeX commands, and $...$ math wrappers.
    """
    s = title
    # Strip paired **bold** markers (no space between ** and text)
    s = re.sub(r'\*\*(\S[^*]*\S|\S)\*\*', r'\1', s)
    # Strip paired *italic* markers (no space between * and text)
    s = re.sub(r'\*(\S[^*]*\S|\S)\*', r'\1', s)
    # \operatorname{name} → name (with trailing space to separate from next token)
    s = re.sub(r'\\operatorname\{([^}]+)\}', r'\1 ', s)
    # \mathcal{X}, \mathbb{X}, \mathrm{X} etc. → X
    s = re.sub(r'\\math\w+\{([^}]+)\}', r'\1', s)
    # \mathcal X (no braces, single letter) → X
    s = re.sub(r'\\math\w+\s+([A-Za-z])', r'\1', s)
    # Strip $...$ wrappers (keep inner content)
    s = re.sub(r'\$([^$]+)\$', r'\1', s)
    # Accents keep their letter (\widehat{SR} → SR), escaped braces become braces
    s = re.sub(r'\\(?:widehat|hat|widetilde|tilde|bar|overline|underline|vec|dot|ddot|boldsymbol|bm)\{([^{}]*)\}',
               r'\1', s)
    s = s.replace(r'\{', '{').replace(r'\}', '}')
    # Symbols as their Unicode character ($k \geq 1$ → k ≥ 1), Greek letters too
    s = re.sub(r'\\([a-zA-Z]+)\b', lambda m: _TEX_SYMBOLS.get(m.group(1), m.group(0)), s)
    # Strip remaining \commands (leave their arguments in place)
    s = re.sub(r'\\[a-zA-Z]+', '', s)
    # Collapse multiple spaces
    s = re.sub(r'  +', ' ', s).strip()
    return s


_SUP_SYMBOLS = {'TM': '™', 'tm': '™', '™': '™', 'R': '®', '®': '®', 'SM': '℠', 'sm': '℠',
                '2122': '™', '00ae': '®', '00AE': '®', '2120': '℠'}   # also as Unicode codes (broken pages)
_SUPERSCRIPT = str.maketrans('0123456789+-=()n', '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ')


def sup_symbols(text):
    """<sup>TM</sup> → ™, <sup>R</sup> → ®, <sup>SM</sup> → ℠ (marker writes superscripts as HTML)."""
    return re.sub(r'<sup>\s*(' + '|'.join(_SUP_SYMBOLS) + r')\s*</sup>', lambda m: _SUP_SYMBOLS[m.group(1)], text)


def clean_heading_text(text):
    """A title or heading as plain text for links and frontmatter: ™/®/℠ as symbols, a footnote marker at
    the end removed (…returns<sup>1</sup>), other superscripts as Unicode (R<sup>2</sup> → R²) or plain
    text, '|' as ' / ' (it breaks [[#heading]] links), no trailing spaces."""
    text = sup_symbols(text)
    text = re.sub(r'\s*<sup>[^<]{1,4}</sup>\s*$', '', text)
    text = re.sub(r'(?<=[\w.)?!])\s*(?:(?:\\\*){1,3}|[†‡§]{1,3})\s*$', '', text)   # …UNCERTAINTY\* (footnote marker)
    text = re.sub(r'<sup>([^<]*)</sup>',
                  lambda m: m.group(1).translate(_SUPERSCRIPT) if re.fullmatch(r'[0-9+\-=()n]+', m.group(1))
                  else m.group(1), text)
    # Crossref titles can be wrapped XML: '1/\n      <i>N</i>\n      Portfolio' is '1/N Portfolio'
    text = re.sub(r'(?<=[/(\[-])\s*\n\s*', '', text)
    text = re.sub(r'</?(?:sub|sup|em|strong|i|b|span)\b[^>]*>', '', text)
    text = re.sub(r'(\*\*|__)(.+?)\1', r'\2', text)      # **bold** (marker bolds titles): no markup in frontmatter
    text = re.sub(r'\s+', ' ', text)
    return re.sub(r'\s*\|\s*', ' / ', text).strip()


def link_safe_headings(content):
    """Headings that links can point to, cleaned by clean_heading_text()."""
    return re.sub(r'^(#{1,6} )(.*)$', lambda m: m.group(1) + clean_heading_text(m.group(2)), content, flags=re.M)


def build_index(content, min_level=2):
    """Build a nested index from markdown headings: each heading sits one step (2 spaces) below the
    nearest heading above it with a lower level. Steps of one keep it a nested list; a bigger jump
    (e.g. ## straight to ####) would render as a code block in CommonMark/Obsidian."""
    # Outside code blocks: '# comment' lines in code are not headings
    prose = re.sub(r'^(```|~~~).*?^\1[^\n]*$', '', content, flags=re.MULTILINE | re.DOTALL)
    headings = re.findall(r'^(#{' + str(min_level) + r',6})\s+(.+)$', prose, re.MULTILINE)
    if not headings:
        return None
    repeated = {t for t in (t for _, t in headings) if sum(1 for _, x in headings if x == t) > 1}
    lines, parents = [], []   # (level, title) of the headings the current one is nested in
    for hashes, title in headings:
        while parents and parents[-1][0] >= len(hashes):
            parents.pop()
        indent = '  ' * len(parents)
        # A repeated title ('Exercises' in every chapter) links through its parent: [[#2 Data#Exercises]]
        path = f'{parents[-1][1]}#{title}' if title in repeated and parents else title
        parents.append((len(hashes), title))
        display = _heading_display(title)
        if display != path:
            lines.append(f'{indent}- [[#{path}|{display}]]')
        else:
            lines.append(f'{indent}- [[#{path}]]')
    return '\n'.join(lines)


def _toc_section(toc, heading='Contents'):
    """Wrap a TOC block in a collapsed callout with a trailing divider, for consistent note structure."""
    body = '\n'.join(f'> {line}' if line.strip() else '>' for line in toc.splitlines())
    return f'> [!note]- {heading}\n{body}\n\n---'


def strip_title_suffix(title):
    """Strip trailing site-name suffix when title has 3+ parts (e.g. 'Page - Section - Site').
    Two-part titles like 'Commands - Developer Documentation' are kept as-is."""
    if not title:
        return title
    parts = re.split(r'\s+[-—|]\s+', title)
    if len(parts) >= 3:
        return re.sub(r'\s+[-—|]\s+[^-—|]+$', '', title).strip()
    return title


def _dedup_note_tags(note):
    """Remove duplicate tags from a note's YAML frontmatter (case-insensitive, order preserved)."""
    m = re.search(r'(tags:\n)((?:  - [^\n]+\n)+)', note)
    if not m:
        return note
    seen = set()
    deduped = []
    for line in m.group(2).splitlines():
        key = line.strip().removeprefix('- ').lower()
        if key not in seen:
            seen.add(key)
            deduped.append(line)
    return note[:m.start()] + m.group(1) + '\n'.join(deduped) + '\n' + note[m.end():]


def title_from_content(content):
    """Extract title from first # or ## heading, or return empty string."""
    for prefix in (r'^# ', r'^## '):
        m = re.search(prefix + r'(.+)$', content, re.MULTILINE)
        if m:
            return m.group(1).strip()
    return ''


def read_only(args):
    """No --project and no --category: print the content instead of saving it."""
    return args.project is None and args.category is None


def print_note(note):
    """Print a built note without its frontmatter (read-only mode)."""
    print(re.sub(r'^---\n.*?\n---\n\n?', '', note, count=1, flags=re.DOTALL).strip())


def _note_urls(text):
    """The url: values in a note's frontmatter."""
    m = re.search(r'^url:\n((?:  - [^\n]+\n)+)', text[:4000], re.M)
    return {u.strip('"') for u in re.findall(r'  - (.+)', m.group(1))} if m else set()


def free_filename(save_dir, filename, note, source_url=None):
    """filename, or filename-2, -3… when a note of that name already holds another source, so a
    note never overwrites a different one (a note from the same source is replaced: a re-fetch).
    Without a title (untitled), the name comes from the URL instead (rfc6298, page name)."""
    if filename == 'untitled' and source_url:
        path = urlparse(source_url).path.rstrip('/')
        filename = vault._slug(os.path.splitext(os.path.basename(path))[0] or urlparse(source_url).netloc) or filename
    name, n, urls = filename, 1, _note_urls(note) | ({source_url} if source_url else set())
    while os.path.exists(path := os.path.join(save_dir, f'{name}.md')):
        with open(path, encoding='utf-8', errors='replace') as f:
            if _note_urls(f.read(4000)) & urls:
                break
        n += 1
        name = f'{filename}-{n}'
    if name != filename:
        print(f'{filename}.md already holds another page — saving as {name}.md', file=sys.stderr)
    return name


def save_note(note, args, subdir, filename, images_dict=None, source_url=None, finish=None, copies=None,
              download=None):
    """Write a note to {vault}/[category/][project/]{subdir}/{filename}.md, with its images in img/
    (copies: see download_images).
    finish(note, save_dir, filename) can change the note just before it is written (the Python code's
    YouTube download; defuddle-web does download, [url, video quality, audio quality], itself). Returns
    the folder and the filename used (free_filename may add -2 so another note isn't overwritten)."""
    if (program := compiled.program()) and (answer := compiled.call(
            program, 'save', note=note, category=args.category, project=args.project, subdir=subdir, filename=filename,
            source_url=source_url, images_dict=images_dict, number_from=1, download=download,
            copies={url: base64.b64encode(data).decode() for url, data in (copies or {}).items()})):
        print(answer['saved'])   # defuddle-web: the whole save, in Rust
        return answer['save_dir'], answer['filename']
    save_dir = vault.get_save_dir(vault.get_vault_path(), args.category, args.project, subdir)
    os.makedirs(save_dir, exist_ok=True)
    filename = free_filename(save_dir, filename, note, source_url)
    if ENABLE_IMAGES:
        note = page_images.download_images(note, save_dir, filename, images_dict=images_dict, source_url=source_url,
                               copies=copies)
    if finish:
        note = finish(note, save_dir, filename)
    if (program := compiled.program()) and (cleaned := compiled.call(program, 'clean', note=note)):
        note = cleaned['note']   # defuddle-web: the same clean-ups
    else:
        note = pdf_clean.label_lists(pdf_clean.drop_empty_quotes(pdf_clean.fix_reference_list(
            _dedup_note_tags(mdtext.markdown_for_html(note)))))
    files.write_text(os.path.join(save_dir, f'{filename}.md'), note)
    print(f'Saved to {vault.format_saved_path(args.category, args.project, subdir, filename)}')
    return save_dir, filename

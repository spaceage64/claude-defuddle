"""Markdown of papers: structure, keywords and LaTeX metadata."""

import html, re
from lib import latex_md, mdtext, pdf_clean


def fix_paper_markdown(md, latex=False):
    """Sanitise pandoc markdown output for Obsidian compatibility.
    latex: the markdown comes from LaTeX source, so an image's alt text is the figure caption."""
    # Code fences with pandoc attributes (``` {.c language="c"}) -> ``` c
    md = re.sub(r'^([ \t]*`{3,})[ \t]*\{\.([\w+#-]+)[^}\n]*\}[ \t]*$', r'\1 \2', md, flags=re.MULTILINE)
    # 0. Convert standalone $\eqref{label}$ / $\ref{label}$ to plain (label) —
    #    Obsidian MathJax does not support \eqref and renders (???)
    md = re.sub(r'\$\\(?:eqref|ref)\{([^}]+)\}\$', r'(\1)', md)
    # 0b. Replace unsupported MathJax commands with supported equivalents
    _MATH_CMD_REMAP = {
        r'\bm{':         r'\boldsymbol{',    # bm package bold → boldsymbol
        r'\mathbbm{':    r'\mathbb{',        # bbm package → standard blackboard bold
        r'\underbracket': r'\underbrace',    # mathtools → standard
        r'\overbracket':  r'\overbrace',     # mathtools → standard
    }
    for bad, good in _MATH_CMD_REMAP.items():
        md = md.replace(bad, good)
    # \bm\cmd (no braces) → \boldsymbol{\cmd}
    md = re.sub(r'\\bm(\\[a-zA-Z]+)', r'\\boldsymbol{\1}', md)

    # 1. Normalise LaTeX math delimiters: \[...\] → $$...$$ and \(...\) → $...$
    md = re.sub(r'\\\[\s*\n(.*?)\n\s*\\\]', lambda m: f'$$\n{m.group(1)}\n$$', md, flags=re.DOTALL)
    md = re.sub(r'\\\[(.*?)\\\]', r'$$\1$$', md, flags=re.DOTALL)
    md = re.sub(r'\\\((.*?)\\\)', r'$\1$', md)

    # 2a. Clean equation-ref links before display math isolation: [$$label$$](#ref) → (label)
    md = re.sub(r'\[\$\$([^$]+)\$\$\]\(#[^)]*\)', r'(\1)', md)
    # 2b. Strip internal cross-ref links: [text](#anchor) → text
    md = re.sub(r'\[([^\]]*)\]\(#[^)]*\)', r'\1', md)
    # 2c. Clean pandoc citation blocks: strip @ signs, replace ; with ,
    # [@Key] → [Key], [@K1; @K2; @K3] → [K1, K2, K3]
    def _clean_citation(m):
        inner = m.group(1)
        inner = inner.replace('@', '').replace(';', ',')
        inner = re.sub(r',\s*,', ',', inner)  # collapse double commas
        return '[' + re.sub(r'\s+', ' ', inner).strip(', ') + ']'
    md = re.sub(r'\[(@[^\]]+)\]', _clean_citation, md)
    # 2d. Citation comma: [12 Theorem 4.1] → [12, Theorem 4.1]
    md = re.sub(r'\[(\d+)\s+([A-Za-z])', r'[\1, \2', md)

    # 2. Strip pandoc label/anchor constructs not supported by Obsidian
    # []{#label}, []{#label label="..."}, <span ...></span>
    md = re.sub(r'\[\]\{[^}]*\}', '', md)
    md = re.sub(r'<span[^>]*></span>', '', md)
    # Strip {#id} attributes from headings: ## Heading {#s:intro} → ## Heading
    md = re.sub(r'^(#{1,6}.*?)\s*\{#[^}]*\}\s*$', r'\1', md, flags=re.MULTILINE)

    # 3. Strip cross-reference HTML links, keeping inner text: <a href="..." ...>text</a>
    md = re.sub(r'<a\s[^>]*>(.*?)</a>', r'\1', md, flags=re.DOTALL)
    # Strip pandoc link attribute blocks: [text](url){reference-type="..." ...} → [text](url)
    md = re.sub(r'(\[[^\]]*\]\([^)]*\))\{[^}]*reference-type[^}]*\}', r'\1', md)
    # Strip bare {reference-type="..."} attribute blocks on plain text
    md = re.sub(r'\{[^}]*reference-type[^}]*\}', '', md)

    # 4. Convert <figure> blocks to markdown images with captions
    # pandoc writes bitmap figures as <img> and PDF/EPS figures as <embed>; a figure made of
    # sub-figures has several. All become images, the caption goes below them as text, because
    # Obsidian doesn't show alt text. The numbered captions are kept, as a block can hold two
    # figures side by side; without numbers the last <figcaption> is the main one.
    _fig_src = r'<(?:img|embed)[^>]+src=["\']([^"\']+)["\']'
    def _caption_md(text):
        return re.sub(r'^Figure (\d+)\.', r'**Figure \1.**', text.strip())
    def _caption_text(raw):
        # MathML holds the rendered formula and its LaTeX: keep only the LaTeX
        raw = re.sub(r'<math\b.*?<annotation[^>]*>(.*?)</annotation>.*?</math>', r'$\1$', raw, flags=re.DOTALL)
        return html.unescape(re.sub(r'<[^>]+>', '', raw)).strip()
    def _figure_to_md(m):
        block = m.group(0)
        srcs = re.findall(_fig_src, block)
        caps = [_caption_text(c) for c in re.findall(r'<figcaption>(.*?)</figcaption>', block, re.DOTALL)]
        captions = [_caption_md(c) for c in ([c for c in caps if re.match(r'Figure \d+\.', c)] or caps[-1:])]
        images = '\n'.join(f'![]({s})' for s in srcs)
        found = [s for s in srcs if latex_md._FIGURE_LABELS.get(s.strip())]
        text = latex_md.figure_text_callout([(f'({chr(97 + srcs.index(s))})' if len(srcs) > 1 else '', latex_md._FIGURE_LABELS[s.strip()])
                                    for s in found]) if latex else ''
        data = '\n\n'.join(latex_md.figure_data_callout(latex_md._FIGURE_DATA.get(s.strip()))
                             for s in srcs if latex_md._FIGURE_DATA.get(s.strip())) if latex else ''
        return '\n' + '\n\n'.join(x for x in [images, *captions, text, data] if x) + '\n'
    md = re.sub(r'<figure[^>]*>.*?</figure>', _figure_to_md, md, flags=re.DOTALL)
    if latex:
        def _image_md(m):
            src = m.group(2).strip()
            extra = [latex_md.figure_text_callout([('', latex_md._FIGURE_LABELS[src])]) if latex_md._FIGURE_LABELS.get(src) else '',
                     latex_md.figure_data_callout(latex_md._FIGURE_DATA.get(src))]
            return '\n\n'.join(x for x in [f'![]({m.group(2)})', _caption_md(m.group(1)), *extra] if x)
        md = re.sub(r'^!\[(.+)\]\(([^)\n]+)\)(?:\{[^}\n]*\})?[ \t]*$', _image_md, md, flags=re.MULTILINE)
    # Pandoc attributes after an image: ![](a.png){#fig:a width="\\linewidth"}
    md = re.sub(r'(!\[[^\n]*?\]\([^)\n]*\))\{[^}\n]*\}', r'\1', md)
    # Stray <embed> outside a <figure> (e.g. a PDF figure inside a table)
    md = re.sub(r'<embed[^>]+src=["\']([^"\']+)["\'][^>]*/?>', r'\n![](\1)\n', md)

    # 5. Clean and isolate $$...$$ display math blocks
    # Multi-line environments need an aligned/gathered wrapper to render in Obsidian MathJax.
    # equation: strip (single-line, no alignment markers). Others: remap to aligned equivalent.
    _MATH_ENV_REMAP = {
        'align': 'aligned', 'eqnarray': 'aligned', 'flalign': 'aligned', 'alignat': 'aligned',
        'gather': 'gathered', 'multline': 'aligned',
    }
    def _isolate_display_math(m):
        inner = m.group(1)
        inner = re.sub(r'\\begin\{equation\}', '', inner)
        inner = re.sub(r'\\end\{equation\}', '', inner)
        for env, repl in _MATH_ENV_REMAP.items():
            inner = re.sub(r'\\begin\{' + env + r'\}', r'\\begin{' + repl + '}', inner)
            inner = re.sub(r'\\end\{' + env + r'\}', r'\\end{' + repl + '}', inner)
        inner = re.sub(r'\\nonumber\b\s*', '', inner)  # not needed without numbering
        inner = re.sub(r'\\label\{[^}]*\}', '', inner)
        inner = re.sub(r'^\s*\\quad\s*', '', inner, flags=re.MULTILINE)
        return f'\n$$\n{inner.strip()}\n$$\n'
    md = re.sub(r'\$\$(.+?)\$\$', _isolate_display_math, md, flags=re.DOTALL)

    # 5b. Unwrap ::: fenced divs that have only an ID (e.g. table/figure wrappers).
    # These have no class so _fenced_div_to_bold won't match them; just strip the delimiters.
    md = re.sub(r'^:{3,}\s*\{#[^}]+\}\s*\n(.*?)^:{3,}\s*$',
                lambda m: m.group(1).rstrip('\n'), md, flags=re.MULTILINE | re.DOTALL)

    # 5c. Convert pandoc ::: fenced divs (theorem environments) to bold-label format.
    # Done after display math isolation so $$-blocks inside theorem environments render correctly.
    # For proof: content already starts with "*Proof.*" — just unwrap.
    # For all others: prepend bold label.
    _DIV_LABELS = {
        'theorem': 'Theorem', 'lemma': 'Lemma', 'corollary': 'Corollary',
        'proposition': 'Proposition', 'definition': 'Definition', 'remark': 'Remark',
        'example': 'Example', 'conjecture': 'Conjecture', 'proof': None,
    }
    def _fenced_div_to_bold(m):
        class_name = (m.group(1) or m.group(2) or '').strip().lower()
        content_inner = m.group(3).strip()
        # Special case: bibliography — emit as # References with [N] numbered items
        if class_name == 'thebibliography':
            body = re.sub(r'^\d+\s*\n+', '', content_inner)  # strip leading arg (e.g. "10")
            paras = [p.strip() for p in re.split(r'\n\n+', body) if p.strip()]
            numbered = '\n\n'.join(f'[{i + 1}] {p}' for i, p in enumerate(paras))
            return '# References\n\n' + numbered
        label = _DIV_LABELS.get(class_name, class_name.title())
        if label is None:  # proof — content already begins with "*Proof.*"
            return content_inner
        # Extract injected \textbf{N} theorem number if present (no brackets)
        num_m = re.match(r'\*\*(\d+(?:\.\d+)*)\*\*\s*', content_inner)
        if num_m:
            num = num_m.group(1)
            content_inner = content_inner[num_m.end():]
            return f'**{label} {num}.** {content_inner}'
        return f'**{label}.** {content_inner}'
    md = re.sub(
        r'^:{3,}\s*(?:\{[^}]*\.(\w+)[^}]*\}|(\w+))\s*\n(.*?)^:{3,}\s*$',
        _fenced_div_to_bold, md, flags=re.MULTILINE | re.DOTALL)

    # 6. Fix specific KaTeX-incompatible commands (from markxiv)
    md = re.sub(r'(\\mathcal\{[^}]*\})\{', r'\1_{', md)
    md = re.sub(r'\\textsc\{([^}]*)\}', r'\\textbf{\1}', md)
    md = re.sub(r'\\mathbbm\{([^}]*)\}', r'\\mathbb{\1}', md)

    # 7. Strip remaining HTML tags (preserve math blocks verbatim)
    md = mdtext._strip_html_preserve_math(md)

    # 8. Convert pandoc simple tables to pipe tables for reliable Obsidian rendering
    md = pdf_clean._convert_simple_tables(md)

    # 8.5. Re-number table captions (pandoc drops LaTeX counter; `: text` follows tables)
    def _renumber_captions(md):
        table_n = 0
        lines = md.split('\n')
        result = []
        for line in lines:
            m = re.match(r'^:\s+(.+)', line)
            if m:
                j = len(result) - 1
                while j >= 0 and not result[j].strip():
                    j -= 1
                if j >= 0 and result[j].lstrip().startswith('|'):
                    table_n += 1
                    text = re.sub(r'\s*\{#[^}]*\}\s*$', '', m.group(1))   # pandoc's {#tab:label}
                    result.append(f'**Table {table_n}.** {text}')
                    continue
            result.append(line)
        return '\n'.join(result)

    md = _renumber_captions(md)

    # 9. Collapse runs of 3+ blank lines to 2
    md = re.sub(r'\n{3,}', '\n\n', md)

    return md

def _extract_paper_keywords(content):
    """Extract and remove a keywords section from paper content.
    Returns (cleaned_content, keywords_list).

    Handles:
    - Heading style:  ## Keywords\\n\\nword1\\n\\nword2  (keywords one per paragraph)
    - Inline label:   Keywords: word1, word2            (plain, bold **, or italic *)
    The label may or may not have a trailing colon, and may or may not be wrapped in
    * or ** markers. Everything up to end-of-line is taken as the keyword list.
    """
    keywords = []

    # 1. Heading style: ## Keywords / ### Key Words (optional colon after label)
    kw_m = re.search(
        r'^#{1,4}\s+[Kk]ey\s*[Ww]ords?:?\s*\n+(.*?)(?=\n#{1,4}\s|\Z)',
        content, re.DOTALL | re.MULTILINE
    )
    if kw_m:
        kw_text = kw_m.group(1).strip()
        # Keywords may be comma-separated on one line, or one per paragraph
        for kw in re.split(r'[,;·•\n]+', kw_text):
            kw = re.sub(r'\*+', '', kw).strip()
            if kw and len(kw) < 60:
                keywords.append(kw)
    else:
        # 2. Inline label: plain / *italic* / **bold** — colon inside or after markers optional
        #    e.g. "Keywords: ..."  "*Key words:* ..."  "**Keywords** ..."
        kw_m = re.search(
            r'^\*{0,2}[Kk]ey\s*[Ww]ords?:?\*{0,2}:?\s+([^\n]+)',
            content, re.MULTILINE
        )
        if kw_m:
            kw_text = kw_m.group(1).strip()
            for kw in re.split(r'[,;·•]', kw_text):
                kw = re.sub(r'\*+', '', kw).strip()
                if kw and len(kw) < 60:
                    keywords.append(kw)

    if kw_m:
        content = content[:kw_m.start()] + content[kw_m.end():]
        content = re.sub(r'\n{3,}', '\n\n', content).strip()
    return content, keywords


def _fix_paper_structure(content, title='', authors=None, ai_paragraphs=False):
    """Fix common structural issues in publisher-formatted (PDF-converted) papers:
    - Strip content before the paper title (publisher headers, logos, etc.)
    - Remove duplicate title headings
    - Normalise abstract heading to ## Abstract and move it to the top
    Returns cleaned content."""
    # 0. Strip publisher preamble (headers, logos, author affiliations, download links, etc.)
    #    Preferred anchor: the Abstract heading — it's the cleanest entry point and naturally
    #    skips all the noise that appears between the title and the body of the paper.
    #    Fallback: search for the paper title, then first author name.
    #    Only an anchor near the start counts: the title can recur at the end (a reference to the
    #    author's thesis of the same name), and cutting there would drop the whole paper.
    near_start = max(5000, len(content) * 0.15)
    anchor = None
    abs_m = re.search(r'^#{1,4}\s+\*{0,3}Abstract\*{0,3}\s*$', content, re.IGNORECASE | re.MULTILINE)
    if abs_m and abs_m.start() <= near_start:
        anchor = abs_m.start()
    else:
        needles = ([title] if title else []) + ([authors[0]] if authors else [])
        for needle in needles:
            m = re.search(r'\s+'.join(map(re.escape, needle.split())), content, re.IGNORECASE)
            if m and m.start() <= near_start:
                anchor = content.rfind('\n', 0, m.start()) + 1
                break
    if anchor:
        content = content[anchor:]

    # 1. Move AI-generated body paragraphs between images and their real captions into the
    #    image alt-text. Datalab/marker emits AI descriptions both as alt-text AND as a
    #    following body paragraph (which may differ). We merge both into the alt-text so the
    #    AI still has full context while keeping the note body clean for human readers.
    #    Format: "Description 1: {original alt} | Description 2: {body text}"
    #    Datalab only: marker and LaTeX output have no AI paragraphs, so text between an image
    #    and its caption is real body text (e.g. a paragraph continued after a page break).
    lines = content.split('\n')
    # Shared vocabulary for figure/table label terms.
    # Require bold markers (**) before the label — Datalab always bolds real captions;
    # plain-text "Figure 2: ..." lines are AI duplicates and must not be treated as captions.
    _cap_vocab  = r'fig(?:ure)?|tab(?:le)?|sch(?:eme)?|pl(?:ate)?|chart|diag(?:ram)?|panel|appendix|app'
    caption_re  = re.compile(rf'(?mi)^\W*\*+(?:{_cap_vocab})\.?\s*\d')
    # Strip a leading bold caption label (e.g. "**Fig. 2.**") from the start of a line.
    cap_label_re = re.compile(rf'^\W*\*+(?:{_cap_vocab})[\w.\s]*?\*+\s*', re.IGNORECASE)
    line_updates  = {}   # line index -> replacement string
    lines_to_remove = set()
    img_re = re.compile(r'^(!\[)(.*?)(\]\([^)]+\))\s*$')
    for i, line in enumerate(lines):
        img_m = img_re.match(line) if ai_paragraphs else None
        if not img_m:
            continue
        # Find the first bolded real caption within 15 lines, before the next image
        cap_idx = None
        for j in range(i + 1, min(i + 16, len(lines))):
            if img_re.match(lines[j]):
                break
            if caption_re.search(lines[j]):
                cap_idx = j
                break
        if cap_idx is None:
            continue
        # Collect all non-empty lines between image and caption (AI-generated; remove from body).
        body_lines   = [lines[j].strip() for j in range(i + 1, cap_idx) if lines[j].strip()]
        body_indices = [j                for j in range(i + 1, cap_idx) if lines[j].strip()]
        # Also include the real caption text in the alt-text (keep it in the body too).
        # Strip the leading bold figure label (e.g. "**Fig. 2.**") — just keep the description.
        cap_text = cap_label_re.sub('', lines[cap_idx].strip()).strip()
        # Merge all sources: original alt-text + AI body paragraphs + real caption.
        # Deduplicate by normalised content (backslash escapes stripped for comparison).
        orig_alt  = img_m.group(2).strip()
        all_descs = ([orig_alt] if orig_alt else []) + body_lines + [cap_text]
        seen_norm = set()
        unique    = []
        for desc in all_descs:
            norm = re.sub(r'\\(.)', r'\1', desc)
            if norm not in seen_norm:
                seen_norm.add(norm)
                unique.append(desc)
        if len(unique) > 1:
            parts   = [f'Description {n}: {desc}' for n, desc in enumerate(unique, start=1)]
            new_alt = ' | '.join(parts)
            line_updates[i] = f'{img_m.group(1)}{new_alt}{img_m.group(3)}'
        for j in body_indices:
            lines_to_remove.add(j)
    if line_updates or lines_to_remove:
        content = '\n'.join(
            line_updates.get(i, l)
            for i, l in enumerate(lines)
            if i not in lines_to_remove
        )

    # 2. Remove duplicate title headings (any level, case-insensitive).
    #    Strip markdown bold/italic markers before comparing so "# **Title**" matches "Title".
    if title:
        _strip_md = lambda t: re.sub(r'[*_`]', '', t)
        title_norm = re.sub(r'\s+', ' ', _strip_md(title).strip().lower())
        def _drop_dup_title(m):
            heading_text = re.sub(r'\s+', ' ', _strip_md(m.group(1)).strip().lower())
            return '' if heading_text == title_norm else m.group(0)
        content = re.sub(r'^#{1,4}\s+(.+?)\s*$', _drop_dup_title, content, flags=re.MULTILINE)

    # 3. Normalise abstract heading and move it to the top of the content
    abs_m = re.search(
        r'^(#{1,4})\s+\*{0,3}Abstract\*{0,3}\s*\n+(.*?)(?=\n#{1,4}\s|\Z)',
        content, re.DOTALL | re.MULTILINE | re.IGNORECASE
    )
    if abs_m:
        abstract_body = abs_m.group(2).strip()
        abstract_section = f'## Abstract\n\n{abstract_body}'
        content = content[:abs_m.start()] + content[abs_m.end():]
        content = abstract_section + '\n\n' + content.lstrip('\n')

    return re.sub(r'\n{3,}', '\n\n', content).strip()

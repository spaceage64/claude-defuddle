"""arXiv LaTeX sources to Markdown."""

import json, os, re, shutil, subprocess, sys, tempfile
from lib import files, imaging, mdtext
from lib.web import http


def get_arxiv_latex(arxiv_id, tmp_dir):
    """Download arXiv LaTeX source and return path to main .tex file."""
    import tarfile as tarmod, gzip as gzmod
    src_path = os.path.join(tmp_dir, 'source.bin')
    http.curl(f'https://arxiv.org/e-print/{arxiv_id}', '-o', src_path, max_time=30, capture=False)
    if not os.path.exists(src_path) or os.path.getsize(src_path) < 100:
        return None
    extract_dir = os.path.join(tmp_dir, 'source')
    os.makedirs(extract_dir, exist_ok=True)
    try:
        with tarmod.open(src_path) as tf:
            tf.extractall(extract_dir)
    except Exception:
        try:
            with gzmod.open(src_path) as gz:
                tex_path = os.path.join(extract_dir, 'main.tex')
                with open(tex_path, 'wb') as f:
                    f.write(gz.read())
                return tex_path
        except Exception:
            return None
    tex_files = []
    for root, names in files.walk(extract_dir):
        for fname in names:
            if not fname.endswith('.tex'):
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, 'r', errors='ignore') as f:
                    # anywhere outside a comment: templates (IEEEtran) open with a long comment block
                    if re.search(r'^[ \t]*\\documentclass', f.read(), re.M):
                        tex_files.append(fpath)
            except Exception:
                pass
    if not tex_files:
        return None
    for preferred in ('main.tex', 'paper.tex', 'article.tex', 'ms.tex'):
        for p in tex_files:
            if os.path.basename(p) == preferred:
                return p
    return tex_files[0]

_PANDOC_KNOWN_ENVS = {
    'document', 'abstract', 'itemize', 'enumerate', 'description',
    'verbatim', 'lstlisting', 'minted', 'quote', 'quotation', 'verse',
    'flushleft', 'flushright', 'center', 'minipage',
    'figure', 'figure*', 'table', 'table*', 'tabular', 'tabular*', 'array',
    'equation', 'equation*', 'align', 'align*', 'gather', 'gather*',
    'multline', 'multline*', 'split', 'cases',
    'pmatrix', 'bmatrix', 'vmatrix', 'Vmatrix', 'matrix', 'smallmatrix',
    'theorem', 'lemma', 'corollary', 'proposition', 'conjecture',
    'definition', 'example', 'remark', 'note', 'exercise', 'problem',
    'proof', 'solution',
    'thebibliography', 'tikzpicture', 'frame',
}

# Common shorthand theorem environments → pandoc-known equivalents
_THEOREM_ENV_MAP = {
    'thm': 'theorem', 'lem': 'lemma', 'cor': 'corollary', 'prop': 'proposition',
    'rem': 'remark', 'defi': 'definition', 'defn': 'definition', 'ex': 'example',
    'conj': 'conjecture', 'obs': 'remark', 'claim': 'theorem', 'fact': 'remark',
    'hyp': 'conjecture', 'ass': 'remark', 'prp': 'proposition',
}

def _expand_simple_macros(content):
    """Expand zero- and one-argument \\newcommand macros (single pass, non-recursive).

    Only expands macros declared in the same file.  Handles the common pattern
    of equation shorthand macros, e.g.:
        \\newcommand{\\eq}[1]{\\begin{equation}\\label{#1}\\quad}
        \\newcommand{\\en}{\\end{equation}}
    so that \\eq{BC} → \\begin{equation}\\label{BC}\\quad and \\en → \\end{equation},
    allowing _collect_labels to correctly track equation counters and labels.

    The \\newcommand definition lines are removed before expansion so that macros
    do not expand inside their own definitions.
    """
    def _brace_end(s, pos):
        """Return the index after the closing '}' of a brace group starting at pos."""
        if pos >= len(s) or s[pos] != '{':
            return pos
        depth = 0
        for i in range(pos, len(s)):
            if s[i] == '{':
                depth += 1
            elif s[i] == '}':
                depth -= 1
                if depth == 0:
                    return i + 1
        return len(s)

    macros_0, macros_1 = {}, {}
    def_spans = []  # (start, end) of each \newcommand block to strip

    for m in re.finditer(r'\\newcommand\s*\{\\(\w+)\}', content):
        name, pos = m.group(1), m.end()
        n_args = 0
        an = re.match(r'\s*\[(\d)\]', content[pos:])
        if an:
            n_args, pos = int(an.group(1)), pos + an.end()
        while pos < len(content) and content[pos] in ' \t\n':
            pos += 1
        if pos >= len(content) or content[pos] != '{':
            continue
        defn_start = pos + 1
        defn_end = _brace_end(content, pos)
        defn = content[defn_start:defn_end - 1]
        # Skip past optional trailing newline so blank lines aren't left behind
        span_end = defn_end
        if span_end < len(content) and content[span_end] == '\n':
            span_end += 1
        def_spans.append((m.start(), span_end))
        if n_args > 1:
            continue
        (macros_1 if n_args == 1 else macros_0)[name] = defn

    # Remove \newcommand definitions so they don't self-expand
    if def_spans:
        parts = []
        prev = 0
        for start, end in sorted(def_spans):
            parts.append(content[prev:start])
            prev = end
        parts.append(content[prev:])
        content = ''.join(parts)

    # Expand 1-arg macros (longest name first to avoid partial matches)
    for name in sorted(macros_1, key=len, reverse=True):
        defn = macros_1[name]
        # LaTeX tokenises \command{arg} with implicit spacing, but string
        # substitution doesn't.  Add a space before #1 when preceded by a
        # letter (end of a command name) so e.g. \langle#1 → \langle #1,
        # preventing \langleAx from being read as a single command name.
        safe_defn = re.sub(r'(?<=[a-zA-Z])#1', ' #1', defn)
        content = re.sub(
            r'\\' + re.escape(name) + r'\{([^{}]*)\}',
            lambda m, d=safe_defn: d.replace('#1', m.group(1)), content)

    # Expand 0-arg macros
    for name in sorted(macros_0, key=len, reverse=True):
        defn = macros_0[name]
        content = re.sub(
            r'\\' + re.escape(name) + r'(?![a-zA-Z])',
            lambda m, d=defn: d, content)

    return content


def _inline_inputs(content, source_dir, depth=0, dirs=None):
    """Replace \\input/\\include of .tex files in the source folder with their text, so figures and
    labels in separate files are numbered together. Also found in the folders of \\graphicspath
    (which a paper can make \\input's search path too)."""
    if dirs is None:
        m = re.search(r'^[^%\n]*\\graphicspath\{((?:\{[^}]*\})+)\}', content, re.MULTILINE)
        dirs = [''] + (re.findall(r'\{([^}]*)\}', m.group(1)) if m else [])
    root = os.path.realpath(source_dir)
    def _sub(m):
        name = m.group(2).strip()
        name = name if name.endswith('.tex') else name + '.tex'
        path = next((p for p in (os.path.realpath(os.path.join(source_dir, d, name)) for d in dirs)
                     if p.startswith(root + os.sep) and os.path.isfile(p)), None)
        if depth >= 5 or not path:
            return m.group(0)
        with open(path, encoding='utf-8', errors='replace') as f:
            return m.group(1) + _inline_inputs(f.read(), source_dir, depth + 1, dirs)
    return re.sub(r'^([^%\n]*)\\(?:input|include)\{([^}]+)\}', _sub, content, flags=re.MULTILINE)


def _braced_end(text, i):
    """Index just after the {…} group that opens at text[i] (nested braces counted), or -1."""
    depth = 0
    for j in range(i, len(text)):
        c = text[j]
        if c == '\\':
            continue
        if c == '{' and (j == 0 or text[j - 1] != '\\'):
            depth += 1
        elif c == '}' and text[j - 1] != '\\':
            depth -= 1
            if depth == 0:
                return j + 1
    return -1


def _source_macros(content, source_dir):
    """Simple macros the paper defines (\\newcommand, \\renewcommand, \\providecommand, \\def,
    \\DeclareMathOperator) in its main file or its own style files (\\usepackage{x} with x.sty in the
    source folder), as {name: (number of arguments, body)}; only those the paper uses, and what they use."""
    texts = [content]
    root = os.path.realpath(source_dir)
    for m in re.finditer(r'^[^%\n]*\\usepackage(?:\[[^\]]*\])?\{([^}]+)\}', content, re.MULTILINE):
        for name in (n.strip() for n in m.group(1).split(',')):
            path = os.path.realpath(os.path.join(source_dir, name + '.sty'))
            if path.startswith(root + os.sep) and os.path.isfile(path):
                with open(path, encoding='utf-8', errors='replace') as f:
                    texts.append(f.read())
    defs = {}
    for text in texts:
        text = re.sub(r'(?<!\\)%.*', '', text)
        for d in re.finditer(r'\\(?:(?:new|renew|provide)command\*?\s*\{?(\\[a-zA-Z]+)\}?\s*(?:\[(\d)\])?'
                             r'|def\s*(\\[a-zA-Z]+)((?:#\d)*)|(DeclareMathOperator)\*?\s*\{(\\[a-zA-Z]+)\})\s*(?=\{)', text):
            end = _braced_end(text, d.end())
            if end < 0 or '@' in text[d.start():end]:
                continue
            body = text[d.end() + 1:end - 1]
            if d.group(5):                        # \DeclareMathOperator{\diag}{diag}
                name, nargs, body = d.group(6), 0, r'\operatorname{' + body + '}'
            else:
                name = d.group(1) or d.group(3)
                nargs = int(d.group(2) or 0) if d.group(1) else len(re.findall(r'#\d', d.group(4) or ''))
            defs.setdefault(name, (nargs, body))
    used, todo = set(), set(re.findall(r'\\[a-zA-Z]+', content)) & set(defs)
    while todo:
        used |= todo
        todo = {c for n in todo for c in re.findall(r'\\[a-zA-Z]+', defs[n][1]) if c in defs} - used
    return {n: defs[n] for n in used}


def _expand_macros(md, macros):
    """The paper's own macros (_source_macros) written out in the markdown's math ($…$ and $$…$$),
    for when pandoc couldn't expand them (it skips style files, and its fallback mode expands nothing)."""
    if not macros:
        return md
    call = re.compile(r'(' + '|'.join(re.escape(n) for n in sorted(macros, key=len, reverse=True)) + r')(?![a-zA-Z])')
    def expand(tex):
        for _ in range(5):                        # macros that use other macros
            out, pos, changed = [], 0, False
            for m in call.finditer(tex):
                if m.start() < pos:
                    continue
                nargs, body = macros[m.group(1)]
                i, args = m.end(), []
                for _ in range(nargs):
                    while i < len(tex) and tex[i] == ' ':
                        i += 1
                    end = _braced_end(tex, i) if i < len(tex) and tex[i] == '{' else -1
                    args.append(tex[i + 1:end - 1] if end > 0 else tex[i:i + 1])
                    i = end if end > 0 else i + 1
                for k, a in enumerate(args, 1):
                    body = body.replace(f'#{k}', a)
                out += [tex[pos:m.start()], '{' + body + '}' if nargs else body + ('' if re.match(r'[^a-zA-Z]', body[-1:] or ' ') else ' ')]
                pos, changed = i, True
            tex = ''.join(out) + tex[pos:]
            if not changed:
                break
        return tex
    return re.sub(r'\$\$.*?\$\$|\$[^$\n]+\$', lambda m: expand(m.group(0)), md, flags=re.S)

def _strip_ensuremath(md):
    """\\ensuremath{x} -> {x}: it only matters outside math, and MathJax doesn't know it."""
    while (i := md.find('\\ensuremath{')) >= 0:
        end = _braced_end(md, i + len('\\ensuremath'))
        if end < 0:
            break
        md = md[:i] + md[i + len('\\ensuremath'):end] + md[end:]
    return md


def _number_figures(content):
    """Prefix each figure caption with "Figure N." the way LaTeX numbers it (pandoc drops the number).
    Sub-figure captions are left alone. Returns (content, {label: number})."""
    content = re.sub(r'^[ \t]*%.*\n', '', content, flags=re.MULTILINE)
    content = re.sub(r'\\iffalse\b.*?\\fi\b', '', content, flags=re.DOTALL)
    labels = {}
    count = [0]

    def _number(fig):
        block = fig.group(0)
        # Sub-figures, and algorithms or tables placed inside a figure, have their own captions
        nested = [s.span() for s in re.finditer(r'\\begin\{(subfigure|algorithm\*?|table\*?)\}.*?\\end\{\1\}', block, re.DOTALL)]
        out, last, current, waiting = [], 0, None, []
        for m in re.finditer(r'\\caption(?:of\{figure\}|(\*?))(?:\[[^\]]*\])?\{|\\label\{([^}]+)\}', block):
            if any(a <= m.start() < b for a, b in nested):
                continue
            if m.group(2):
                if current:
                    labels[m.group(2)] = current
                else:
                    waiting.append(m.group(2))
            elif not m.group(1):
                count[0] += 1
                current = str(count[0])
                labels.update((w, current) for w in waiting)
                waiting = []
                head = '\\caption{' if 'captionof' in m.group(0) else m.group(0)   # pandoc drops \captionof
                out += [block[last:m.start()], head, f'Figure {current}. ']
                last = m.end()
        return ''.join(out) + block[last:]

    return re.sub(r'\\begin\{figure(\*?)\}.*?\\end\{figure\1\}', _number, content, flags=re.DOTALL), labels


def _resolve_figure_refs(content, fig_labels):
    """Replace \\cref/\\Cref/\\autoref to figures with "Figure N" / "Figures N and M"."""
    def _sub(m):
        nums = [fig_labels.get(k.strip()) for k in m.group(1).split(',')]
        if not all(nums):
            return m.group(0)
        if len(nums) == 1:
            return f'Figure {nums[0]}'
        return f'Figures {", ".join(nums[:-1])} and {nums[-1]}'
    return re.sub(r'\\(?:[cC]ref|[aA]utoref)\{([^}]+)\}', _sub, content)


def _resolve_toggles(content):
    """Replace \\iftoggle{name}{a}{b} with the branch set by the paper's \\toggletrue/\\togglefalse."""
    state = {m.group(2): m.group(1) == 'true'
             for m in re.finditer(r'^[^%\n]*\\toggle(true|false)\{(\w+)\}', content, re.MULTILINE)}
    return re.sub(r'\\iftoggle\{(\w+)\}\{([^{}]*)\}\{([^{}]*)\}',
                  lambda m: m.group(2) if state.get(m.group(1)) else m.group(3), content)


def _unwrap_subfigures(tex):
    """Commands pandoc drops together with the images in them -> their content: \\subfigure[..]{body} and
    \\subfloat[..]{body} (the old subfigure/subfig packages), \\scalebox{f}{body} and
    \\resizebox{w}{h}{body} (only the size changes). The subfigure environment is left to pandoc."""
    pattern = re.compile(r'\\(?:sub(?:figure|float)(?![a-zA-Z])\s*(?:\[[^\]]*\])?|scalebox\s*\{[^{}]*\}(?:\s*\[[^\]]*\])?|'
                         r'resizebox\*?\s*\{[^{}]*\}\s*\{[^{}]*\})\s*(?=\{)')
    pos = 0
    while m := pattern.search(tex, pos):
        end = _braced_end(tex, m.end())
        if end < 0:
            break
        tex = tex[:m.start()] + tex[m.end() + 1:end - 1] + tex[end:]
        pos = m.start()
    return tex


def _ieee_commands(tex):
    """IEEE template (IEEEtran) commands pandoc doesn't know, as plain LaTeX: \\IEEEraisesectionheading{x}
    -> x (pandoc drops the \\section in it), \\IEEEPARstart{T}{he} -> The, \\appendices -> \\appendix,
    \\ifCLASSOPTIONcompsoc a \\else b \\fi -> the branch the \\documentclass options choose (otherwise
    both stay, e.g. 'Acknowledgments' twice), and a line break in the \\title -> a space."""
    if 'IEEE' not in tex and '\\ifCLASSOPTION' not in tex:
        return tex
    options = {o.strip() for o in (re.search(r'\\documentclass\[([^\]]*)\]', tex) or ['', ''])[1].split(',')}
    tex = re.sub(r'\\ifCLASSOPTION(\w+)(.*?)(?:\\else\b(.*?))?\\fi\b',
                 lambda m: m.group(2) if m.group(1) in options else (m.group(3) or ''), tex, flags=re.S)
    tex = re.sub(r'\\IEEEPARstart\{([^{}]*)\}\{([^{}]*)\}', r'\1\2', tex)
    tex = re.sub(r'\\appendices\b', r'\\appendix', tex)
    pattern = re.compile(r'\\IEEEraisesectionheading\s*(?=\{)')
    while m := pattern.search(tex):
        end = _braced_end(tex, m.end())
        if end < 0:
            break
        tex = tex[:m.start()] + tex[m.end() + 1:end - 1] + tex[end:]
    if t := re.search(r'\\title\s*(?=\{)', tex):
        end = _braced_end(tex, t.end())
        if end > 0:
            tex = tex[:t.end()] + re.sub(r'\s*\\\\\s*', ' ', tex[t.end():end]) + tex[end:]
    return tex


_ALGORITHMS = {}   # placeholder -> markdown of an algorithm block (_algorithms), put back after pandoc

_ALGO_OPEN = {'while': ('while', 'do'), 'for': ('for', 'do'), 'forall': ('for all', 'do'), 'if': ('if', 'then'),
              'loop': ('loop', ''), 'repeat': ('repeat', ''), 'procedure': ('procedure', ''), 'function': ('function', '')}
_ALGO_MID = {'elsif': ('else if', 'then'), 'elseif': ('else if', 'then'), 'else': ('else', '')}
_ALGO_CLOSE = {'endwhile': 'end while', 'endfor': 'end for', 'endif': 'end if', 'endloop': 'end loop',
               'until': 'until', 'endprocedure': 'end procedure', 'endfunction': 'end function'}


def _algo_text(t):
    """LaTeX text in an algorithm line as markdown (math stays as it is)."""
    t = re.sub(r'\\label\{[^}]*\}|\\(?:small|footnotesize|scriptsize)\b|\\fontsize\{[^}]*\}\{[^}]*\}\\selectfont', '', t)
    t = re.sub(r'\\(?:textbf|mathbf)\{([^{}]*)\}', r'**\1**', t)
    t = re.sub(r'\\(?:emph|textit)\{([^{}]*)\}', r'*\1*', t)
    t = re.sub(r'\\texttt\{([^{}]*)\}|\{\\tt\s+([^{}]*)\}', lambda m: f'`{m.group(1) or m.group(2)}`', t)
    return re.sub(r'\s+', ' ', t.replace('~', ' ')).strip()


def _algorithms(tex):
    """algorithm floats with algorithmic/algpseudocode steps (which pandoc can't read: it glues them into
    one quoted line) -> a placeholder, and the markdown for it in _ALGORITHMS: '**Algorithm N.** caption',
    **Input:**/**Output:**, then each step as a list item with its line number (when the paper numbers
    them) and **while … do**, **if … then**, **end while**… in bold, nested by depth."""
    _ALGORITHMS.clear()
    count = [0]
    def steps(body, numbered):
        out, depth, n = [], 0, 0
        cmd = re.compile(r'\\(?i:(state|statex|require|ensure|return|comment|print|' + '|'.join(
            list(_ALGO_OPEN) + list(_ALGO_MID) + list(_ALGO_CLOSE)) + r'))\b\s*')
        pieces = list(cmd.finditer(body))
        for k, m in enumerate(pieces):
            name = m.group(1).lower()
            rest = body[m.end():pieces[k + 1].start() if k + 1 < len(pieces) else len(body)]
            arg = ''
            if rest.startswith('{'):
                end = _braced_end(rest, 0)
                if end > 0:
                    arg, rest = rest[1:end - 1], rest[end:]
            if name in ('procedure', 'function') and rest.lstrip().startswith('{'):   # \Procedure{name}{args}
                r = rest.lstrip(); end = _braced_end(r, 0)
                arg, rest = f'{arg}({r[1:end - 1]})', r[end:]
            text = _algo_text(' '.join(x for x in (arg, rest) if x.strip()))
            if name in ('require', 'ensure'):
                out.append(f'**{"Input" if name == "require" else "Output"}:** {text}')
                continue
            if name in _ALGO_CLOSE:
                depth = max(0, depth - 1)
                line = f'**{_ALGO_CLOSE[name]}**' + (f' {text}' if name == 'until' and text else '')
            elif name in _ALGO_MID:
                word, then = _ALGO_MID[name]
                line = f'**{word}**' + (f' {_algo_text(arg)} **{then}**' if then else '')
                if rest.strip():
                    line += ' ' + _algo_text(rest)
                depth = max(0, depth - 1)
            elif name in _ALGO_OPEN:
                word, do = _ALGO_OPEN[name]
                cond = _algo_text(arg)
                line = f'**{word}**' + (f' {cond}' if cond else '') + (f' **{do}**' if do else '')
                if rest.strip():
                    line += ' ' + _algo_text(rest)
            elif name == 'return':
                line = f'**return** {text}'
            elif name == 'comment':   # a side note on the step before it
                if out and out[-1].lstrip().startswith('- '):
                    out[-1] += f' *▷ {text}*'
                    continue
                line = f'*▷ {text}*'
            else:
                line = text
            if not line:
                continue
            if numbered and name != 'statex':
                n += 1
                line = f'`{n}` {line}'
            out.append(('    ' * depth) + '- ' + line)
            if name in _ALGO_OPEN or name in _ALGO_MID:   # the steps after it are one level deeper
                depth += 1
        return out
    def fix(m):
        block = m.group(0)
        algo = re.search(r'\\begin\{algorithmic\}(\[[^\]]*\])?(.*?)\\end\{algorithmic\}', block, re.S)
        caption, raw_caption = '', ''
        if c := re.search(r'\\caption(?:\[[^\]]*\])?(?=\{)', block):
            end = _braced_end(block, c.end())
            if end > 0:
                raw_caption = block[c.end() + 1:end - 1]
                caption = _algo_text(raw_caption)
                block = block[:c.start()] + block[end:]
        if not algo:
            if not block.startswith('\\begin{algorithm'):
                return m.group(0)
            # steps written as a list or text (often in a framed box, which pandoc drops with them):
            # the content for pandoc, without the frame, with the caption under it
            count[0] += 1
            inner = re.sub(r'^\\begin\{algorithm\*?\}(?:\[[^\]]*\])?|\\end\{algorithm\*?\}$', '', block.strip())
            inner = re.sub(r'\\(?:begin|end)\{minipage\}(?:\[[^\]]*\])?(?:\{[^{}]*\})?|\\label\{[^}]*\}|\\vskip\s*-?[\d.]+\w+', '', inner)
            inner = re.sub(r'\\(?:fbox|framebox|boxed)\s*(?=\{)', '', inner)
            return f'\n\n{inner}\n\n\\textbf{{Algorithm {count[0]}.}} {raw_caption}\n\n'
        count[0] += 1
        lines = steps(algo.group(2), bool(algo.group(1)))
        head = [f'**Algorithm {count[0]}.**' + (f' {caption}' if caption else '')]
        body = [l for l in lines if l.startswith('**')] + [''] + [l for l in lines if not l.startswith('**')]
        key = f'DEFUDDLEALGORITHM{count[0]}X'
        _ALGORITHMS[key] = '\n'.join(head + [''] + body).strip()
        return f'\n\n{key}\n\n'
    tex = re.sub(r'\\begin\{algorithm\*?\}.*?\\end\{algorithm\*?\}', fix, tex, flags=re.S)
    return re.sub(r'\\begin\{algorithmic\}.*?\\end\{algorithmic\}', fix, tex, flags=re.S)   # outside a float


def _alltt(tex):
    """alltt (code with LaTeX commands in it, e.g. bold keywords) -> lstlisting: the commands' text kept,
    escaped characters plain, so the code becomes a fenced code block like any listing (C when its
    lines end in ';', else text)."""
    def plain(m):
        code = m.group(1)
        for _ in range(3):           # nested \textbf{\emph{…}}
            code = re.sub(r'\\(?:textbf|textit|texttt|textrm|textsf|emph|underline|mbox|text|textcolor\{[^{}]*\})'
                          r'\{((?:[^{}]|\\[{}])*)\}', r'\1', code)
        code = re.sub(r'\$\\(gg|ll|ge|le|neq)\$', lambda e: {'gg': '>>', 'll': '<<', 'ge': '>=', 'le': '<=', 'neq': '!='}[e.group(1)], code)
        code = re.sub(r'\\textbackslash(?:\{\})?', '\\\\', code)
        code = re.sub(r'\\(?:textasciitilde|~)(?:\{\})?', '~', code)
        code = re.sub(r'\\\^(?:\{\})?', '^', code)
        code = re.sub(r'\\([{}_%&#$])', r'\1', code)
        code = re.sub(r'^\s*\\(?:small|footnotesize|scriptsize|normalsize)\s*$\n?', '', code, flags=re.M)
        language = 'c' if re.search(r';\s*$', code, re.M) else 'text'
        return f'\\begin{{lstlisting}}[language={language}]' + code + '\\end{lstlisting}'
    return re.sub(r'\\begin\{alltt\}(.*?)\\end\{alltt\}', plain, tex, flags=re.S)


def _listing_figures(tex):
    """A figure that holds program code (lstlisting, \\lstinputlisting, verbatim, minted) or a table and
    no image -> the code or table with its caption after it as a paragraph, '**Figure N.** caption':
    pandoc writes them inside a figure as HTML, which the figure clean-up can't keep. A one-cell table
    around code (\\begin{tabular}{c}) goes too. (A table drawn as a diagram is cut from the PDF first.)"""
    def fix(m):
        body = m.group(2)
        code = re.search(r'\\begin\{(?:lstlisting|verbatim|minted)\}|\\lstinputlisting', body)
        if '\\includegraphics' in body or not (code or '\\begin{tabular' in body):
            return m.group(0)
        caption = ''
        if c := re.search(r'\\caption(?:\[[^\]]*\])?(?=\{)', body):
            end = _braced_end(body, c.end())
            if end > 0:
                caption = body[c.end() + 1:end - 1].strip()
                body = body[:c.start()] + body[end:]
        body = re.sub(r'\\label\{[^}]*\}|\\(?:begin|end)\{minipage\}(?:\[[^\]]*\])?(?:\{[^{}]*\})?', '', body)
        if code:
            body = re.sub(r'\\begin\{tabular\}\{[^}]*\}|\\end\{tabular\}', '', body)
        caption = re.sub(r'^Figure (\d+)\.\s*', r'\\textbf{Figure \1.} ', caption)
        return body + (f'\n\n{caption}\n\n' if caption else '')
    return re.sub(r'\\begin\{figure(\*?)\}(?:\[[^\]]*\])?(.*?)\\end\{figure\1\}', fix, tex, flags=re.S)


def _preprocess_latex(content):
    """Preprocess LaTeX so pandoc can parse it without choking."""
    content = _algorithms(_listing_figures(_alltt(_unwrap_subfigures(_ieee_commands(content)))))
    # Size and alignment environments only change the look; pandoc makes nested ::: blocks of them,
    # which hide what is inside (a table, the bibliography) from the clean-up after it
    content = re.sub(r'\\(?:begin|end)\{(?:tiny|scriptsize|footnotesize|small|normalsize|large|Large|LARGE|huge|Huge|'
                     r'center|flushleft|flushright)\}', '', content)
    # Expand simple \newcommand macros so structural commands like \begin/\end
    # are visible to _collect_labels even when wrapped in paper-specific shorthands.
    content = _expand_simple_macros(content)
    content = _resolve_toggles(content)
    # Strip optional spacing args from \\ line breaks in math: \\[6pt] → \\
    content = re.sub(r'\\\\(\[\s*-?[\d.]+\s*(?:pt|em|ex|cm|mm|in|bp|pc|sp)\s*\])', r'\\\\', content)   # also \\[-0.3cm]
    # Strip \iffalse...\fi blocks (commented-out code)
    content = re.sub(r'\\iffalse\b.*?\\fi\b', '', content, flags=re.DOTALL)
    # tcolorbox definitions (#1 in their options stops pandoc); the boxes then pass as plain environments
    for m in reversed(list(re.finditer(r'\\(?:(?:re)?newtcb\w*|(?:re)?newtcolorbox|(?:New|Renew|Declare|Provide)T(?:ColorBox|CB\w*)|tcbset)\b', content))):
        i = m.end()
        while True:
            rest = content[i:].lstrip()
            i = len(content) - len(rest)
            if rest.startswith('['):
                i = _bracket_end(content, i)
            elif rest.startswith('{'):
                end = _braced_end(content, i)
                i = end
                if m.group(0) == '\\tcbset' or not re.match(r'\s*[\[{]', content[i:]):
                    break
            else:
                break
            if i < 0:
                break
        if i > 0:
            content = content[:m.start()] + content[i:]
    # Strip \newtheorem declarations so pandoc does not add its own sequential
    # numbering before our injected \textbf{N} markers.  Counter information is
    # parsed from the *raw* source (before this step) in latex_to_markdown.
    content = re.sub(
        r'\\newtheorem\{[^}]+\}(?:\[[^\]]*\])?(?:\{[^}]*\})?(?:\[[^\]]*\])?[^\n]*\n?',
        '', content)
    # Map shorthand theorem environments to pandoc-known equivalents
    for short, full in _THEOREM_ENV_MAP.items():
        content = re.sub(
            r'\\begin\{' + re.escape(short) + r'\}(\[[^\]]*\])?(\{[^}]*\})*',
            r'\\begin{' + full + r'}', content)
        content = re.sub(r'\\end\{' + re.escape(short) + r'\}',
                         r'\\end{' + full + r'}', content)
    # Replace remaining unknown environments with \begin{quote}/\end{quote}
    used = set(re.findall(r'\\begin\{(\w+\*?)\}', content))
    for env in used - _PANDOC_KNOWN_ENVS:
        content = re.sub(
            r'\\begin\{' + re.escape(env) + r'\}(\[[^\]]*\])?(\{[^}]*\})*',
            r'\\begin{quote}', content)
        content = re.sub(r'\\end\{' + re.escape(env) + r'\}', r'\\end{quote}', content)
    return content

def _run_pandoc(pre_path, out_path, cwd, fmt='latex'):
    """Run pandoc -f {fmt} -t markdown. Returns True on success."""
    try:
        result = subprocess.run(
            ['pandoc', '-f', fmt, '-t', 'markdown', '--wrap=none', f'--resource-path={cwd}', '-o', out_path, pre_path],
            capture_output=True, cwd=cwd, timeout=60
        )
    except subprocess.TimeoutExpired:
        print(f'pandoc ({fmt}) timed out.', file=sys.stderr)
        return False
    return result.returncode == 0 and os.path.exists(out_path)

_NUMBERED_THEOREM_ENVS = {
    'theorem', 'lemma', 'corollary', 'proposition', 'conjecture',
    'definition', 'remark', 'example',
}
_NUMBERED_EQ_ENVS = {
    'equation', 'align', 'gather', 'multline', 'eqnarray', 'flalign', 'alignat',
}

def _parse_newtheorem(content):
    """Parse \\newtheorem declarations; return (env_counter, counter_within) dicts."""
    env_counter    = {}   # canonical_env -> counter_name
    counter_within = {}   # counter_name  -> 'section' | None
    for m in re.finditer(
            r'\\newtheorem\{(\w+)\}(?:\[(\w+)\])?\{[^}]*\}(?:\[(\w+)\])?', content):
        env, shared, within = m.group(1), m.group(2), m.group(3)
        canonical = _THEOREM_ENV_MAP.get(env, env)
        if shared:
            env_counter[canonical] = _THEOREM_ENV_MAP.get(shared, shared)
        else:
            env_counter[canonical] = canonical
            counter_within[canonical] = within
    for env in _NUMBERED_THEOREM_ENVS:
        if env not in env_counter:
            env_counter[env] = env
            counter_within.setdefault(env, 'section')
    return env_counter, counter_within


def _sec_number(sec, level, appendix):
    """A section number as LaTeX prints it: 2.1, or after \\appendix A, A.1."""
    parts = [str(n) for n in sec[:level + 1]]
    if appendix and sec[0]:
        parts[0] = chr(64 + sec[0]) if sec[0] <= 26 else parts[0]
    return '.'.join(parts)


_APPENDIX_START = re.compile(r'^[ \t]*\\appendi(?:x|ces)\b')


def _collect_labels(content, nt_data=None):
    """Scan preprocessed LaTeX and return {label: number_string}.

    Processes \\newtheorem declarations, section/theorem/equation counters.
    Labels are collected unconditionally after each line's counter updates so
    they are correctly associated even when \\label appears inside nested envs
    (e.g. \\label inside \\begin{bmatrix} inside \\begin{equation}).

    nt_data: optional (env_counter, counter_within) tuple from _parse_newtheorem
    called on the raw (pre-preprocessed) source.  If omitted, parsed from content.
    """
    env_counter, counter_within = nt_data if nt_data else _parse_newtheorem(content)
    sec       = [0, 0, 0]
    thm_cnt   = {}
    eq_cnt    = [0]
    labels    = {}
    env_stack = []  # list of (canonical_env_name, number_string)

    appendix = False
    for line in content.split('\n'):
        if _APPENDIX_START.match(line):   # sections are lettered from here: A, A.1
            appendix, sec[:] = True, [0, 0, 0]
        # ── Section commands ─────────────────────────────────────────────────
        sec_level = None
        for level, cmd in enumerate(['section', 'subsection', 'subsubsection']):
            m_sec = re.search(r'\\' + cmd + r'(?!\w)(\*?)\s*\{', line)
            if m_sec:
                if not m_sec.group(1):
                    sec[level] += 1
                    for j in range(level + 1, 3):
                        sec[j] = 0
                    for c, w in counter_within.items():
                        if w == 'section':
                            thm_cnt[c] = 0
                    eq_cnt[0] = 0
                    sec_level = level
                break

        # ── \begin{env}: push numbered envs onto stack ───────────────────────
        bm = re.search(r'\\begin\{(\w+\*?)\}', line)
        if bm:
            raw_env   = bm.group(1)
            starred   = raw_env.endswith('*')
            base_env  = raw_env.rstrip('*')
            canonical = _THEOREM_ENV_MAP.get(base_env, base_env)
            if not starred and canonical in env_counter:
                ctr = env_counter[canonical]
                thm_cnt[ctr] = thm_cnt.get(ctr, 0) + 1
                n = (f'{sec[0]}.{thm_cnt[ctr]}'
                     if counter_within.get(ctr) == 'section' and sec[0]
                     else str(thm_cnt.get(ctr, 1)))
                env_stack.append((canonical, n))
            elif not starred and base_env in _NUMBERED_EQ_ENVS:
                eq_cnt[0] += 1
                n = f'{sec[0]}.{eq_cnt[0]}' if sec[0] else str(eq_cnt[0])
                env_stack.append(('__eq__', n))

        # ── Collect labels — unconditional, after all counter updates ────────
        # This correctly handles \label inside nested envs (e.g. bmatrix inside
        # equation) because the enclosing numbered env is already on the stack.
        if '\\label' in line:
            if env_stack:
                ctx_num = env_stack[-1][1]
            elif sec_level is not None:
                ctx_num = _sec_number(sec, sec_level, appendix)
            else:
                ctx_num = None
            if ctx_num:
                for lm in re.finditer(r'\\label\{([^}]+)\}', line):
                    labels.setdefault(lm.group(1), ctx_num)

        # ── \end{env}: pop stack ─────────────────────────────────────────────
        em = re.search(r'\\end\{(\w+\*?)\}', line)
        if em and env_stack:
            canonical = _THEOREM_ENV_MAP.get(em.group(1).rstrip('*'),
                                              em.group(1).rstrip('*'))
            if env_stack[-1][0] in (canonical, '__eq__'):
                env_stack.pop()

    return labels


def _inject_ref_numbers(content, labels, nt_data=None):
    """Replace \\ref{}/\\eqref{} with resolved numbers, inject theorem/section
    numbers into the LaTeX source so pandoc preserves them in its output.

    Theorem numbers: injects \\textbf{N} on the line after \\begin{env} —
    pandoc emits this as **N** inside the ::: fenced div, which
    _fenced_div_to_bold then extracts as the theorem label number.
    (No brackets: pandoc escapes [ and ] → \\[ \\] which breaks matching.)

    Section numbers: prefixes \\section{title} → \\section{N. title}.

    nt_data: optional (env_counter, counter_within) from _parse_newtheorem on
    raw source (before \\newtheorem stripping).  Needed for counter-sharing info.
    """
    if not labels:
        return content

    def _sub_ref(m):
        n = labels.get(m.group(1))
        return n if n else m.group(0)

    def _sub_eqref(m):
        n = labels.get(m.group(1))
        return f'({n})' if n else m.group(0)

    content = re.sub(r'\\eqref\{([^}]+)\}', _sub_eqref, content)
    content = re.sub(r'\\ref\{([^}]+)\}',   _sub_ref,   content)

    # Second pass: inject theorem numbers and section numbers
    env_counter, counter_within = nt_data if nt_data else _parse_newtheorem(content)
    sec     = [0, 0, 0]
    thm_cnt = {}
    eq_cnt  = [0]

    out_lines = []
    appendix = False
    for line in content.split('\n'):
        if _APPENDIX_START.match(line):   # sections are lettered from here: A, A.1
            appendix, sec[:] = True, [0, 0, 0]
        # ── Section: inject number into title ────────────────────────────────
        sec_injected = False
        for level, cmd in enumerate(['section', 'subsection', 'subsubsection']):
            m_sec = re.search(r'\\' + cmd + r'(?!\w)(\*?)\s*\{', line)
            if m_sec:
                if not m_sec.group(1):
                    sec[level] += 1
                    for j in range(level + 1, 3):
                        sec[j] = 0
                    for c, w in counter_within.items():
                        if w == 'section':
                            thm_cnt[c] = 0
                    eq_cnt[0] = 0
                    n = _sec_number(sec, level, appendix)
                    # Insert number at start of the section title argument
                    insert_pos = m_sec.end()  # position right after '{'
                    line = line[:insert_pos] + n + '. ' + line[insert_pos:]
                    sec_injected = True
                break

        # ── \begin{env}: inject \textbf{[N]} marker ──────────────────────────
        bm = re.search(r'\\begin\{(\w+\*?)\}', line)
        if bm and not sec_injected:
            raw_env   = bm.group(1)
            starred   = raw_env.endswith('*')
            base_env  = raw_env.rstrip('*')
            canonical = _THEOREM_ENV_MAP.get(base_env, base_env)
            if not starred and canonical in env_counter:
                ctr = env_counter[canonical]
                thm_cnt[ctr] = thm_cnt.get(ctr, 0) + 1
                n = (f'{sec[0]}.{thm_cnt[ctr]}'
                     if counter_within.get(ctr) == 'section' and sec[0]
                     else str(thm_cnt.get(ctr, 1)))
                out_lines.append(line)
                # \textbf{N} survives pandoc as **N** — detected by _fenced_div_to_bold
                # (no brackets: pandoc escapes [ and ] → \[ \] which breaks matching)
                out_lines.append(r'\textbf{' + n + r'}')
                continue

        out_lines.append(line)

    return '\n'.join(out_lines)


_FIGURE_LABELS = {}   # figure file as the LaTeX names it -> the text in it (figure_labels), for the note


def _clean_label(text):
    """A label from a .pstex_t \\put: its text without the font and colour commands around it."""
    text = re.sub(r'\\(?:SetFigFont\{[^}]*\}\{[^}]*\}\{[^}]*\}\{[^}]*\}\{[^}]*\}|color\[[^\]]*\]\{[^}]*\}|smash|makebox'
                  r'(?:\([^)]*\))?(?:\[[^\]]*\])?)', '', text)
    maths = re.findall(r'\$[^$]+\$', text)
    if maths:                  # the label is its formula; braces around it belonged to the font commands
        return ' '.join(maths)
    return re.sub(r'\s+', ' ', text.replace('{', '').replace('}', '')).strip(' %')


def _pstex_layout(pstex):
    """An xfig figure's labels with where they are, as lines: the points along its horizontal axis
    left to right (the axis: a label at the far left, such as the origin 0, and one at the far right,
    such as the variable y, at one height; labels close to that height lie on it), then the other
    labels with their place (top right, middle…). From the \\put positions in the .pstex_t."""
    pic = re.findall(r'\\begin\{picture\}\((\d+),(\d+)\)\((-?\d+),(-?\d+)\)', pstex)
    if not pic:
        return []
    w, h, x0, y0 = map(int, pic[-1])
    items = []
    for x, y, body in re.findall(r'\\put\((-?\d+),(-?\d+)\)\{(.*?)\}%?\s*(?=\\put|%|\\end\{picture\}|$)', pstex, re.S):
        label = _clean_label(body)
        if label and w and h:
            items.append(((int(x) - x0) / w, (int(y) - y0) / h, label))
    if not items:
        return []
    axis = next((ly for lx, ly, _ in items if lx <= 0.05
                 for rx, ry, _ in items if rx >= 0.9 and abs(ry - ly) <= 0.05), None)
    on_axis = sorted((it for it in items if axis is not None and abs(it[1] - axis) <= 0.15), key=lambda it: it[0])
    def place(x, y):
        v = 'bottom' if y < 1 / 3 else 'top' if y > 2 / 3 else 'middle'
        u = 'left' if x < 1 / 3 else 'right' if x > 2 / 3 else ''
        return f'{v} {u}'.strip() if u or v != 'middle' else 'centre'
    rest = [f'{l} ({place(x, y)})' for x, y, l in items if (x, y, l) not in on_axis
            and not re.fullmatch(r'\$?-?[\d.]+\$?', l)]
    lines = ['Along the horizontal axis, left to right: ' + ' · '.join(l for _, _, l in on_axis)] if len(on_axis) >= 3 else []
    if rest:
        lines.append(('Elsewhere: ' if lines else '') + ' · '.join(rest))
    if not lines:   # no axis found: every label with its place
        lines = [' · '.join(f'{l} ({place(x, y)})' for x, y, l in items if not re.fullmatch(r'\$?-?[\d.]+\$?', l))]
    return [l for l in lines if l]


def figure_labels(path, pstex=None):
    """The text in a figure as lines, for readers that can't see it (Claude, search): the LaTeX labels of
    an xfig figure (its .pstex_t) with where they are (_pstex_layout), else the text of an EPS/PS/PDF
    figure on one line, without its axis numbers (pdftotext, else Ghostscript with a stricter filter).
    [] for bitmaps or when nothing usable is found."""
    if pstex:
        return _pstex_layout(pstex)
    gs = shutil.which('gs') or shutil.which('gswin64c')
    if not re.search(r'\.(?:e?ps|pdf)$', path or '', re.I):
        return []
    number = re.compile(r'[-−+\d.\s,()%]+')
    labels = []
    if shutil.which('pdftotext') and (path.lower().endswith('.pdf') or gs):
        # pdftotext reads by position, so a symbol set a little higher or lower (≈, ±, Greek) stays in its
        # line and rotated text comes out whole; an EPS/PS figure goes to PDF first
        with tempfile.TemporaryDirectory() as tmp:
            pdf = path
            if not path.lower().endswith('.pdf'):
                pdf = os.path.join(tmp, 'figure.pdf')
                if subprocess.run([gs, '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-dEPSCrop', '-sDEVICE=pdfwrite',
                                   f'-sOutputFile={pdf}', path], capture_output=True).returncode:
                    return []
            try:
                text = subprocess.run(['pdftotext', pdf, '-'], capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
            except (OSError, subprocess.SubprocessError):
                return []
        labels = [l.strip() for l in text.splitlines() if l.strip() and not number.fullmatch(l.strip())]
    elif gs:
        # Ghostscript alone reads line by line by height: keep only what reads well (legends, labels and
        # values of six characters or more, or with a word or an '='), not the loose letters and signs
        # that rotated or raised text breaks into
        try:
            text = subprocess.run([gs, '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-sDEVICE=txtwrite', '-sOutputFile=-', path],
                                  capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
        except (OSError, subprocess.SubprocessError):
            return []
        labels = [t.strip() for line in text.splitlines() for t in re.split(r'\s{2,}', line)
                  if (re.search(r'[A-Za-z\u0370-\u03ff]{3,}|\S\s*=\s*\S', t) or len(t.strip()) >= 6)
                  and not number.fullmatch(t.strip())]
    labels = list(dict.fromkeys(labels))
    return [' · '.join(labels)] if labels else []


def figure_text_callout(labels):
    """The text in a figure as a callout under it: one line as a normal callout, more as a folded one.
    labels: [(sub-figure label or '', [lines])]."""
    lines = [(f'{name}: ' if name else '') + line for name, figure in labels for line in figure]
    if not lines:
        return ''
    if len(lines) == 1 and len(lines[0]) <= 160:
        return f'> [!info] Text in the figure (for AI)\n> {lines[0]}'
    return '> [!info]- Text in the figure (for AI)\n' + '\n'.join(f'> {l}' for l in lines)


def figure_data_callout(lines):
    """The data of a plot (_pgfplots_data) as a folded callout under the figure."""
    if not lines:
        return ''
    return '> [!info]- Data in the figure (for AI)\n' + '\n'.join(f'> {l}'.rstrip() for l in lines)


def _render_pstex(name, source_dir, macros=''):
    """An xfig figure exported for LaTeX (X.pstex_t: the labels as LaTeX over the drawing X.ps) as a PNG
    in source_dir, the labels typeset: Ghostscript turns the drawing into a PDF, Tectonic typesets the
    figure, the PDF is rendered (_rasterize). Without Tectonic only the drawing, unlabelled. Returns the
    PNG's file name, or None."""
    gs = shutil.which('gs') or shutil.which('gswin64c')
    base = os.path.splitext(name)[0]
    try:
        with open(os.path.join(source_dir, name), encoding='utf-8', errors='replace') as f:
            pstex = f.read()
    except OSError:
        return None
    out = os.path.join(source_dir, f'{base}-pstex.png')
    drawings = re.findall(r'\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}', pstex)
    with tempfile.TemporaryDirectory() as tmp:
        for d in drawings:
            src = next((os.path.join(source_dir, d + e) for e in ('', '.ps', '.eps', '.pdf')
                        if os.path.isfile(os.path.join(source_dir, d + e))), None)
            if not src:
                return None
            if src.endswith('.pdf'):
                shutil.copy(src, os.path.join(tmp, os.path.basename(src)))
                continue
            if not gs:
                return None
            pdf = os.path.splitext(os.path.basename(src))[0] + '.pdf'
            if subprocess.run([gs, '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-dEPSCrop', '-sDEVICE=pdfwrite',
                               f'-sOutputFile={os.path.join(tmp, pdf)}', src], capture_output=True).returncode:
                return None
            pstex = pstex.replace('{' + d + '}', '{' + pdf + '}')
        if shutil.which('tectonic'):
            with open(os.path.join(tmp, 'figure.pstex_t'), 'w', encoding='utf-8', newline='\n') as f:
                f.write(pstex)
            for extra in ('', macros):          # the paper's own macros only when the labels need them
                doc = ('\\documentclass[border=2pt]{standalone}\n\\usepackage{graphicx,color,amsmath,amssymb}\n'
                       + extra + '\n\\begin{document}\n\\input{figure.pstex_t}\n\\end{document}\n')
                with open(os.path.join(tmp, 'figure.tex'), 'w', encoding='utf-8', newline='\n') as f:
                    f.write(doc)
                try:
                    r = subprocess.run(['tectonic', '-X', 'compile', 'figure.tex'], cwd=tmp, capture_output=True, timeout=600)
                except subprocess.TimeoutExpired:
                    break
                if r.returncode == 0 and imaging._rasterize(os.path.join(tmp, 'figure.pdf'), 'pdf', out):
                    _FIGURE_LABELS[os.path.basename(out)] = figure_labels(out, pstex)
                    return os.path.basename(out)
                if not macros:
                    break
        print(f'WARNING: the labels of figure {base} were not typeset (' + ('Tectonic failed' if shutil.which('tectonic')
              else 'needs Tectonic: brew install tectonic') + '); the drawing is shown without them.', file=sys.stderr)
        pdfs = [f for f in files.listdir(tmp) if f.endswith('.pdf') and f != 'figure.pdf']
        if pdfs and imaging._rasterize(os.path.join(tmp, pdfs[0]), 'pdf', out):
            _FIGURE_LABELS[os.path.basename(out)] = figure_labels(out, pstex)
            return os.path.basename(out)
    return None


def _render_pstex_figures(tex, source_dir):
    """\\input{X.pstex_t} (xfig figures with LaTeX labels, which pandoc drops) -> \\includegraphics of the
    figure rendered as a PNG (_render_pstex)."""
    if '.pstex_t' not in tex:
        return tex
    preamble = tex.split('\\begin{document}', 1)[0]
    macros = '\n'.join(l for l in preamble.splitlines()
                        if re.match(r'\s*\\(?:(?:re)?newcommand|DeclareMathOperator|def\\)', l))
    def sub(m):
        png = _render_pstex(m.group(2).strip(), source_dir, macros)
        return m.group(1) + (f'\\includegraphics{{{png}}}' if png else m.group(0)[len(m.group(1)):])
    return re.sub(r'^([^%\n]*)\\input\{([^}]+\.pstex_t)\}', sub, tex, flags=re.MULTILINE)


# ─── Figures drawn in LaTeX ───────────────────────────────────────────────────
# A figure drawn in the source (TikZ, pgfplots, PSTricks, picture, xymatrix, an xfig .pstex_t) has
# no image file and pandoc drops it. It is cut from the paper's PDF instead: the drawings above its
# caption, as a small PDF that becomes a PNG like any PDF figure. Its text for the AI comes from the
# source where that knows it better (xfig labels, pgfplots data), else from the cut-out PDF.

_FIGURE_DATA = {}   # rendered figure file -> lines of its "Data in the figure" callout (pgfplots)
_DRAWN = re.compile(r'\\begin\{(tikzpicture|pspicture|picture)\}|\\xymatrix\s*\{|\\input\{[^}]+\.pstex_t\}')
# A figure of code or an algorithm stays text; any other figure without an image file (also one built
# from a tabular: a diagram of boxes) is looked for in the PDF, which only finds it when there are
# drawings above its caption
_TEXT_FIGURE = re.compile(r'\\begin\{(?:lstlisting|verbatim|Verbatim|alltt|minted|algorithmic|algorithm2e|listing)\}'
                          r'|\\lstinputlisting|\\inputminted|\\verbatiminput')
DATA_ROWS_MAX = 30   # a plot with more points is summed up (count and ranges) instead of tabled

_FIGURE_CROP = r'''
import sys, json, re, collections, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
src, out_dir, numbers = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
doc = pymupdf.open(src)
sizes = collections.Counter()
for page in doc:
    for b in page.get_text('dict')['blocks']:
        for l in b.get('lines', []):
            for sp in l['spans']:
                sizes[round(sp['size'], 1)] += len(sp['text'])
body = sizes.most_common(1)[0][0] if sizes else 10

def region_above(page, cap):
    # the drawings above a caption, with the text between them (sub-captions, labels), up to body text
    W, H = page.rect.width, page.rect.height
    left, right = (0, W) if cap.width > 0.55 * W else ((0, W / 2 + 5) if cap.x1 <= W / 2 + 20 else (W / 2 - 5, W))
    col = right - left
    inside = lambda r: r.y1 <= cap.y0 + 3 and r.x0 >= left - 5 and r.x1 <= right + 5
    margin = lambda r: r.y1 < 0.08 * H or r.y0 > 0.92 * H
    lines = [d for d in page.get_drawings()     # without the rules of a running header or footer
             if not (margin(d['rect']) and d['rect'].height < 2 and d['rect'].width > 0.3 * W)]
    items = [(r, 'drawing') for r in page.cluster_drawings(drawings=lines) if inside(r) and not (r.height < 2 and r.width > 0.5 * W)]
    items += [(pymupdf.Rect(i['bbox']), 'drawing') for i in page.get_image_info() if inside(pymupdf.Rect(i['bbox']))]
    headers = []
    for b in page.get_text('dict')['blocks']:
        r = pymupdf.Rect(b['bbox'])
        if b['type'] != 0 or not inside(r) or r.y1 > cap.y0 - 1:
            continue
        spans = [sp for l in b['lines'] for sp in l['spans'] if sp['text'].strip()]
        size = max(spans, key=lambda sp: len(sp['text']))['size'] if spans else 0
        beside = any(d.y0 < r.y1 - 2 and r.y0 + 2 < d.y1 for d, k in items if k == 'drawing')   # at a drawing's height
        prose = size >= body - 0.3 and not beside
        prose = prose or re.match(r'\s*(?:Figure|Fig\.?|Table)\s*\d+\s*[.:|\u2014\u2013-]',   # another float's caption
                                  ''.join(sp['text'] for sp in spans[:3]), re.I) is not None
        framed = any(d.contains(r) for d, k in items if k == 'drawing')     # text in a drawn box
        if margin(r) and not any(d.intersects(r) for d, k in items if k == 'drawing'):
            headers.append(r)                                              # running header or footer
            continue
        items.append((r, 'body' if prose and not framed else 'text'))
    region = None
    for r, kind in sorted(items, key=lambda it: -it[0].y1):
        if r.y1 < (region.y0 if region else cap.y0) - 30 or kind == 'body':
            break
        region = r if region is None else region | r
    if region is None or not any(k == 'drawing' and r.intersects(region) for r, k in items) or region.height < 10:
        return None
    region = (region + (-3, -3, 3, 3)) & page.rect
    for h in headers:
        if h.y1 < 0.5 * H and h.y1 > region.y0:
            region.y0 = h.y1 + 2             # and the rule under it
    return region

found = {}
for n in numbers:
    pat = re.compile(r'^\s*(?:Figure|Fig\.?)\s*' + str(n) + r'\s*[.:|—–-]', re.I)
    for page in doc:
        caps = [pymupdf.Rect(b[:4]) for b in page.get_text('blocks') if b[6] == 0 and pat.match(b[4])]
        region = next((r for r in (region_above(page, c) for c in caps) if r), None)
        if region:
            break
    if not region:
        continue
    out = pymupdf.open()
    p = out.new_page(width=region.width, height=region.height)
    p.show_pdf_page(p.rect, doc, page.number, clip=region)
    path = f'{out_dir}/drawn-figure-{n}.pdf'
    out.save(path)
    found[n] = path
print(json.dumps(found))
'''


def _split_side_by_side(tex):
    """A figure block holding several figures side by side, each in a minipage with its own caption ->
    one figure block per minipage, so each keeps its image and caption (pandoc keeps only one caption
    per block). Captions of sub-figures, algorithms or tables inside the block don't count."""
    def split(m):
        block, star = m.group(0), m.group(1)
        if len(_figure_numbers(block)) < 2:
            return block
        parts = list(re.finditer(r'\\begin\{minipage\}.*?\\end\{minipage\}', block, re.S))
        if len(parts) < 2 or not all(len(_figure_numbers(p.group(0))) == 1 for p in parts):
            return block
        if len(_figure_numbers(block)) != len(parts):
            return block                                     # a caption outside the minipages too
        head = re.match(r'\\begin\{figure\*?\}(\[[^\]]*\])?', block).group(0)
        inner = lambda p: re.sub(r'^\\begin\{minipage\}(?:\[[^\]]*\])*(?:\{[^{}]*\})?|\\end\{minipage\}$', '', p.group(0))
        return '\n'.join(f'{head}\n\\centering{inner(p)}\n\\end{{figure{star}}}' for p in parts)
    return re.sub(r'\\begin\{figure(\*?)\}.*?\\end\{figure\1\}', split, tex, flags=re.DOTALL)


def _figure_numbers(block):
    """The numbers' places in a figure block: one per top-level \\caption (not in sub-figures, tables
    or algorithms inside it), counted the way _number_figures counts them."""
    nested = [s.span() for s in re.finditer(r'\\begin\{(subfigure|algorithm\*?|table\*?)\}.*?\\end\{\1\}', block, re.DOTALL)]
    return [m for m in re.finditer(r'\\caption(?:of\{figure\}|(\*?))(?:\[[^\]]*\])?\{', block)
            if not m.group(1) and not any(a <= m.start() < b for a, b in nested)]


def _option(opts, key):
    """The value of key=value in a pgfplots option list, braces and outer $…$ kept as LaTeX."""
    m = re.search(r'(?:^|[,\[\s])' + re.escape(key) + r'\s*=\s*', opts)
    if not m:
        return ''
    i = m.end()
    if opts[i:i + 1] == '{':
        end = _braced_end(opts, i)
        return opts[i + 1:end - 1].strip() if end > 0 else ''
    return re.match(r'[^,\]]*', opts[i:]).group(0).strip()


def _bracket_end(text, i):
    """Index just after the [...] group opening at text[i] (nested brackets and braces counted)."""
    depth = 0
    for j in range(i, len(text)):
        if text[j] in '[{':
            depth += 1
        elif text[j] in ']}':
            depth -= 1
            if depth == 0:
                return j + 1
    return -1


def _number(v):
    try:
        return float(v)
    except ValueError:
        return None


def _pgfplots_data(block, source_dir):
    """The data of the pgfplots plots in a figure, as callout lines: axis titles, then the points as a
    table (one column per plot when they share their x values), a formula with its domain, or the
    count and ranges of a long series."""
    lines = []
    for name, value in re.findall(r'\\def\\(\w+)\{([^{}]*)\}', block):     # \def\xmax{7} in the figure
        block = re.sub(r'\\' + name + r'(?![A-Za-z])', lambda _: value, block)
    plain = lambda t: re.sub(r'\\(?:textsc|textbf|textit|emph|text|mathrm)\{([^{}]*)\}', r'\1', t).strip()
    for ax in re.finditer(r'\\begin\{(axis|semilogxaxis|semilogyaxis|loglogaxis)\}', block):
        end = block.find('\\end{' + ax.group(1) + '}', ax.end())
        body = block[ax.end():end if end > 0 else len(block)]
        opts = ''
        if body.lstrip().startswith('['):
            k = body.index('[')
            close = _bracket_end(body, k)
            opts, body = body[k:close], body[close:]
        xlabel, ylabel = _option(opts, 'xlabel'), _option(opts, 'ylabel')
        legend = [l.strip() for l in _option(opts, 'legend entries').split(',') if l.strip()]
        m = re.search(r'\\legend\{', body)
        if m:
            e = _braced_end(body, m.end() - 1)
            legend = [l.strip() for l in body[m.end():e - 1].split(',')]
        plots, i = [], 0
        for p in re.finditer(r'\\addplot3?\+?', body):
            if p.start() < i:
                continue
            j = p.end()
            popts = ''
            while body[j:j + 1].isspace():
                j += 1
            if body[j:j + 1] == '[':
                close = _bracket_end(body, j)
                popts, j = body[j:close], close
            rest = body[j:].lstrip()
            j = len(body) - len(rest)
            name = ''
            entry = re.search(r'\\addlegendentry\{([^}]*)\}', body[j:].split('\\addplot')[0])
            if entry:
                name = entry.group(1).strip()
            if rest.startswith('coordinates'):
                k = rest.index('{')
                e = _braced_end(rest, k)
                pts = re.findall(r'\(\s*([^,()]+?)\s*,\s*([^,()]+?)\s*(?:,[^()]*)?\)', rest[k:e])
                plots.append({'name': name, 'points': pts})
            elif rest.startswith('table'):
                t = rest[5:].lstrip()
                topts = ''
                if t.startswith('['):
                    close = _bracket_end(t, 0)
                    topts, t = t[:close], t[close:].lstrip()
                if t.startswith('{'):
                    e = _braced_end(t, 0)
                    arg = t[1:e - 1].strip()
                    path = os.path.realpath(os.path.join(source_dir, arg))
                    text = arg
                    if '\n' not in arg and path.startswith(os.path.realpath(source_dir) + os.sep) and os.path.isfile(path):
                        with open(path, encoding='utf-8', errors='replace') as f:
                            text = f.read()
                    rows = [re.split(r'[\s,;]+', l.strip()) for l in text.replace('\\\\', '\n').splitlines()
                            if l.strip() and not l.lstrip().startswith(('%', '#'))]
                    head = rows[0] if rows and not all(_number(v) is not None for v in rows[0]) else None
                    rows = rows[1:] if head else rows
                    cols = head or []
                    xi = cols.index(_option(topts, 'x')) if _option(topts, 'x') in cols else 0
                    yi = cols.index(_option(topts, 'y')) if _option(topts, 'y') in cols else 1
                    pts = [(r[xi], r[yi]) for r in rows if len(r) > max(xi, yi)]
                    plots.append({'name': name, 'points': pts})
            elif rest.startswith('{'):
                e = _braced_end(rest, 0)
                dom = lambda key: _option(popts, key) or _option(opts, key)
                plots.append({'name': name, 'formula': rest[1:e - 1].strip(), 'three': p.group(0).startswith('\\addplot3'),
                              'domain': dom('domain'), 'ydomain': dom('y domain')})
            i = j
        if not plots:
            continue
        xlabel, ylabel = plain(xlabel), plain(ylabel)
        for k, p in enumerate(plots):
            p['name'] = plain(p['name'] or (legend[k] if k < len(legend) else f'Plot {k + 1}' if len(plots) > 1 else ''))
        if lines:
            lines.append('')                                # the next plot area in the figure
        if xlabel or ylabel:
            lines.append(' · '.join(x for x in [f'x-axis: {xlabel}' if xlabel else '', f'y-axis: {ylabel}' if ylabel else ''] if x))
        for p in plots:
            if 'formula' in p:
                ranges = [f', {v} from {d.split(":")[0].strip()} to {d.split(":")[1].strip()}'
                          for v, d in (('x', p['domain']), ('y', p['ydomain'] if p['three'] else '')) if ':' in d]
                lines.append((f"{p['name']}: " if p['name'] else '') + ('z' if p['three'] else 'y')
                             + f" = {p['formula']}" + ''.join(ranges))
        series = [p for p in plots if p.get('points')]
        xs = [x for x, _ in series[0]['points']] if series else []
        if series and all([x for x, _ in p['points']] == xs for p in series) and len(xs) <= DATA_ROWS_MAX:
            lines += ['', '| ' + ' | '.join([xlabel or 'x'] + [p['name'] or ylabel or 'y' for p in series]) + ' |',
                      '|' + '---|' * (len(series) + 1)]
            lines += ['| ' + ' | '.join([x] + [p['points'][r][1] for p in series]) + ' |' for r, x in enumerate(xs)]
        else:
            for p in series:
                pts = p['points']
                if len(pts) <= DATA_ROWS_MAX:
                    lines += ['', f"{p['name']}:", ''] if p['name'] else ['']
                    lines += [f"| {xlabel or 'x'} | {ylabel or 'y'} |", '|---|---|']
                    lines += [f'| {x} | {y} |' for x, y in pts]
                else:
                    nx = [v for v in (_number(x) for x, _ in pts) if v is not None]
                    ny = [v for v in (_number(y) for _, y in pts) if v is not None]
                    lines += ['', f"{p['name'] + ': ' if p['name'] else ''}{len(pts)} points" + (f', x from {min(nx):g} to {max(nx):g}' if nx else '')
                                 + (f', y from {min(ny):g} to {max(ny):g}' if ny else '')]
    return [l for l in lines if l is not None]


def _crop_drawn_figures(tex, source_dir, pdf):
    """Figures drawn in the source (see _DRAWN) -> \\includegraphics of the figure cut from the paper's
    PDF; pdf() gives the PDF's path (downloaded on first use) or None. A figure that can't be found
    in the PDF is left as it is (xfig figures are then typeset by _render_pstex_figures)."""
    tex = re.sub(r'^[ \t]*%.*\n', '', tex, flags=re.MULTILINE)          # as _number_figures counts
    tex = re.sub(r'\\iffalse\b.*?\\fi\b', '', tex, flags=re.DOTALL)
    blocks, count = [], 0
    for m in re.finditer(r'\\begin\{figure(\*?)\}.*?\\end\{figure\1\}', tex, re.DOTALL):
        caps = _figure_numbers(m.group(0))
        if len(caps) == 1 and not _TEXT_FIGURE.search(m.group(0)) and \
                ('\\includegraphics' not in m.group(0) or _DRAWN.search(m.group(0))):   # a picture inside a drawing
            blocks.append((count + 1, m.span()))
        count += len(caps)
    path = pdf() if blocks and shutil.which('uv') else None
    if not path:
        return tex
    out_dir = tempfile.mkdtemp(dir=source_dir)
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c', _FIGURE_CROP,
                            path, out_dir, json.dumps([n for n, _ in blocks])], capture_output=True, text=True, timeout=600)
        crops = json.loads(r.stdout or '{}')
    except (subprocess.SubprocessError, ValueError):
        crops = {}
    for n, (a, b) in reversed(blocks):
        crop = crops.get(str(n))
        png = f'drawn-figure-{n}.png'
        if not crop or not imaging._rasterize(crop, 'pdf', os.path.join(source_dir, png)):
            continue
        block = tex[a:b]
        pstex = re.search(r'\\input\{([^}]+\.pstex_t)\}', block)
        source = ''
        if pstex:
            try:
                with open(os.path.join(source_dir, pstex.group(1).strip()), encoding='utf-8', errors='replace') as f:
                    source = f.read()
            except OSError:
                pass
        _FIGURE_LABELS[png] = figure_labels(crop, source or None)
        _FIGURE_DATA[png] = _pgfplots_data(block, source_dir)
        # the figure is now the image with its caption and labels (the drawing code, sub-figures and
        # macros are in the image)
        cap = _figure_numbers(block)[0]
        end = _braced_end(block, cap.end() - 1)
        caption = block[cap.start():end] if end > 0 else ''
        env = re.match(r'\\begin\{(figure\*?)\}(\[[^\]]*\])?', block)
        labels = ''.join(re.findall(r'\\label\{[^}]+\}', block))
        block = (f'{env.group(0)}\n\\centering\n\\includegraphics{{{png}}}\n{caption}{labels}\n'
                 f'\\end{{{env.group(1)}}}')
        tex = tex[:a] + block + tex[b:]
        print(f'Figure {n}: drawn in LaTeX, cut from the PDF', file=sys.stderr)
    shutil.rmtree(out_dir, ignore_errors=True)   # the cut-out PDFs would count as figures of the source
    return tex


def latex_to_markdown(tex_path, tmp_dir, pdf=None):
    """Convert LaTeX to Markdown using pandoc (gfm output, markxiv approach). pdf: a function giving the
    paper's PDF (downloaded on first use), for figures drawn in LaTeX (_crop_drawn_figures)."""
    with open(tex_path, encoding='utf-8', errors='replace') as f:
        raw = f.read()
    # Parse \newtheorem BEFORE preprocessing strips them, to preserve counter-
    # sharing info (e.g. \newtheorem{cor}[thm]{Corollary}).
    source_dir = os.path.dirname(tex_path)
    raw = _inline_inputs(raw, source_dir)
    raw = _split_side_by_side(raw)
    if pdf:
        raw = _crop_drawn_figures(raw, source_dir, pdf)
    raw = _render_pstex_figures(raw, source_dir)
    macros = _source_macros(raw, source_dir)
    nt_data = _parse_newtheorem(raw)
    raw, fig_labels = _number_figures(raw)
    preprocessed = _preprocess_latex(raw)
    # Resolve cross-references: replace \ref{}/\eqref{} with numbers and
    # inject \textbf{N} markers into theorem environments.
    labels = {**_collect_labels(preprocessed, nt_data=nt_data), **fig_labels}
    preprocessed = _resolve_figure_refs(preprocessed, fig_labels)
    preprocessed = _inject_ref_numbers(preprocessed, labels, nt_data=nt_data)
    # Inline .bbl bibliography: try \bibliography{name}.bbl → main.bbl →
    # master.bbl → any .bbl in the source directory.
    def _find_bbl(names):
        for name in names:
            p = os.path.join(source_dir, name + '.bbl')
            if os.path.exists(p):
                return p
        for fname in ('main.bbl', 'master.bbl'):
            p = os.path.join(source_dir, fname)
            if os.path.exists(p):
                return p
        for fname in files.listdir(source_dir):
            if fname.endswith('.bbl'):
                return os.path.join(source_dir, fname)
        return None
    def _sub_bbl(m):
        names = [n.strip() for n in m.group(1).split(',')]
        bbl_path = _find_bbl(names)
        if bbl_path:
            with open(bbl_path, encoding='utf-8', errors='replace') as bf:
                return bf.read()
        return m.group(0)
    preprocessed = re.sub(r'\\bibliography\{([^}]+)\}', _sub_bbl, preprocessed)
    # pandoc takes \newblock for a command with an argument and drops the {\em Journal} after it
    # (in a .bbl and in a thebibliography written in the .tex itself)
    preprocessed = re.sub(r'\\newblock\b\s*', ' ', preprocessed)
    for name in re.findall(r'^[^%\n]*?\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}', preprocessed, re.M):
        name = name.strip()
        path = next((os.path.join(source_dir, name + e) for e in ('', '.eps', '.ps', '.pdf')
                     if os.path.isfile(os.path.join(source_dir, name + e))), None)
        if name not in _FIGURE_LABELS and path:
            _FIGURE_LABELS[name] = figure_labels(path)
    pre_path = os.path.join(tmp_dir, 'preprocessed.tex')
    with open(pre_path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(preprocessed)
    out_path = os.path.join(tmp_dir, 'out.md')
    cwd = os.path.dirname(tex_path)
    # Try standard latex first, fall back to latex-latex_macros (no macro expansion)
    if not _run_pandoc(pre_path, out_path, cwd, 'latex'):
        if os.path.exists(out_path):
            os.remove(out_path)
        if not _run_pandoc(pre_path, out_path, cwd, 'latex-latex_macros'):
            return ''
    with open(out_path, encoding='utf-8', errors='replace') as f:
        md = f.read()
    # Strip YAML frontmatter pandoc may emit
    md = re.sub(r'^---\n.*?\n---\n\n?', '', md, count=1, flags=re.DOTALL)
    md = pandoc_grid_tables(md)
    for key, algo in _ALGORITHMS.items():
        md = re.sub(rf'^[> ]*{key}[ \t]*$', lambda m: algo, md, flags=re.M)
    md = _inline_math_one_line(md)
    # A $$ block is already display math: an equation*/displaymath wrapper inside it is an error to MathJax
    md = re.sub(r'\$\$.*?\$\$', lambda m: re.sub(r'\\(?:begin|end)\{(?:equation|displaymath)\*?\}', '', m.group(0)),
                md, flags=re.S)
    return _strip_ensuremath(_expand_macros(md, macros)).strip()


def _inline_math_one_line(md):
    """$…$ formulas that the source wraps over two lines on one line: Obsidian only renders an inline
    formula whose $ signs are on the same line. $$ blocks and code are left alone."""
    parts = re.split(r'(^```.*?^```[ \t]*$|\$\$.*?\$\$)', md, flags=re.S | re.M)
    for i in range(0, len(parts), 2):
        # an opening $ is followed by a non-space and a closing $ preceded by one, so the end of one
        # formula and the start of the next never pass for a formula
        parts[i] = re.sub(r'(?<![\\$])\$(?![$\s])([^$\n]+(?:\n[^$\n]+)+?)(?<!\s)\$(?!\$)',
                          lambda m: '$' + re.sub(r'\s*\n\s*', ' ', m.group(1)) + '$'
                          if '\n\n' not in m.group(1) else m.group(0), parts[i])
    return ''.join(parts)


def pandoc_grid_tables(md):
    """pandoc's grid tables (written when a cell spans rows) as markdown tables Obsidian shows. A grid
    table with cells merged across columns stays as it is. The ': caption' under a table is numbered
    with all the others later (fix_paper_markdown)."""
    def table(m):
        pipe = mdtext.grid_table(m.group(1).rstrip('\n').split('\n'), wrapped=True)
        return m.group(0) if pipe is None else pipe + '\n'
    return re.sub(r'^((?:[+|].*[+|][ \t]*\n?)+)', table, md, flags=re.M)

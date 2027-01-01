"""PDF to Markdown with marker or Datalab, and checks on the result."""

import base64, glob, json, os, re, shutil, subprocess, sys, tempfile, time
from lib.config import (
    AI_API_KEY, AI_LLM, DATALAB_API_KEY, DUPLICATE_IMAGE_DIFF, MARKER_NICE,
    MARKER_PRECISE, MARKER_THREADS, MARKER_TIMEOUT, PDF_PROCESSOR)
from lib import files, imaging, jobs, llm, pdf_clean, pdf_files, programs, state
from lib.web import http, page_images


def pdf_to_markdown(pdf_path):
    """Convert a PDF to markdown + images dict via PDF_PROCESSOR setting.
    A copy fixed by _prepare_pdf() is converted when the PDF needs it; checks use the original.
    With --pages (state.page_range) only those pages are converted and checked.

    Returns (markdown_str, images_dict, method_name).
    """
    with tempfile.TemporaryDirectory() as tmp:
        prepared = pdf_files._prepare_pdf(pdf_path, os.path.join(tmp, 'prepared.pdf'), state.page_range)
        if state.page_range:
            if prepared == pdf_path:
                print(f'Could not select pages {state.page_range} (uv missing?) — converting the whole PDF', file=sys.stderr)
            else:
                print(f'Converting pages {state.page_range} only', file=sys.stderr)
                return _pdf_to_markdown(prepared, prepared)      # checks against those pages, too
        return _pdf_to_markdown(pdf_path, prepared)


def _pdf_to_markdown(pdf_path, convert_path):
    def _try_datalab():
        if not DATALAB_API_KEY:
            return None
        print('Converting PDF via Datalab Marker API...', file=sys.stderr)
        result = http.curl('https://www.datalab.to/api/v1/marker', '-X', 'POST', '-H', f'X-Api-Key: {DATALAB_API_KEY}', '-F', f'file=@{convert_path}', '-F', 'output_format=markdown', '-F', 'mode=balanced', max_time=55)
        try:
            data = json.loads(result.stdout.decode('utf-8', errors='replace'))
            check_url = data.get('request_check_url')
            if check_url:
                print('Waiting for Datalab conversion...', file=sys.stderr)
                for _ in range(60):
                    time.sleep(5)
                    poll = http.curl(check_url, '-H', f'X-Api-Key: {DATALAB_API_KEY}', max_time=10)
                    status = json.loads(poll.stdout.decode('utf-8', errors='replace'))
                    if status.get('status') == 'complete':
                        return status.get('markdown', ''), status.get('images', {}), 'datalab'
                    if status.get('status') == 'failed':
                        print(f'Datalab failed: {status.get("error", "")}', file=sys.stderr)
                        return None
                print('Datalab timed out.', file=sys.stderr)
            else:
                print(f'Datalab error: {data.get("error", "no request URL")}', file=sys.stderr)
        except Exception as e:
            print(f'Datalab error: {e}', file=sys.stderr)
        return None

    def _try_local(precise=None):
        if not _marker_available():
            return None
        python = _marker_python()
        if python is None:
            print('marker could not be set up (see above); install uv, or: pipx install marker-pdf',
                  file=sys.stderr)
            return None
        if precise is None:
            precise = MARKER_PRECISE
            if MARKER_PRECISE == 'auto':
                precise, why = _pdf_needs_precise(convert_path)
                print(f'marker: {"full-page OCR" if precise else "quick mode"} ({why})', file=sys.stderr)
        used['precise'] = precise
        _MARKER_LLM = {   # service, API key flag, model flag
            'gemini': ('marker.services.gemini.GoogleGeminiService', '--gemini_api_key', '--gemini_model_name'),
            'openai': ('marker.services.openai.OpenAIService',       '--openai_api_key', '--openai_model'),
            'claude': ('marker.services.claude.ClaudeService',       '--claude_api_key', '--claude_model_name'),
            'ollama': ('marker.services.ollama.OllamaService',       None,               '--ollama_model'),
        }
        marker_service, key_flag, model_flag = _MARKER_LLM.get(AI_LLM, (None, None, None))
        use_llm = bool(marker_service and (AI_API_KEY or AI_LLM == 'ollama'))
        with tempfile.TemporaryDirectory() as out_dir:
            cmd = _marker_cmd(python, [convert_path, '--output_dir', out_dir, '--output_format', 'markdown'])
            if precise:
                cmd += ['--force_ocr']   # without it inline math can stay broken text (*Xt* instead of $X_t$)
            if use_llm:
                cmd += ['--use_llm', '--llm_service', marker_service]
                if precise:
                    cmd += ['--redo_inline_math']
                if key_flag and AI_API_KEY:
                    cmd += [key_flag, AI_API_KEY]
                # The same models as the summaries and tags: the first one that answers now, since
                # marker takes one model and can't step down to another while converting
                model = llm.available_ai_model()
                cmd += [model_flag, model]
                print(f'Running local marker (with {AI_LLM} LLM, {model})...', file=sys.stderr)
            else:
                print('Running local marker...', file=sys.stderr)
            r = _run_marker(cmd)
            md_files = sorted(glob.glob(os.path.join(out_dir, '**', '*.md'), recursive=True))
            if not md_files:
                error = '\n'.join([l for l in r.stderr.splitlines() if l.strip()][-5:])
                if AI_API_KEY:
                    error = error.replace(AI_API_KEY, '<API key>')
                print(f'marker failed (exit {r.returncode}):\n{error}', file=sys.stderr)
                return None
            with open(md_files[0], encoding='utf-8') as f:
                markdown = f.read()
            _IMG_EXT = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
            images_dict = {}
            for img_file in sorted(glob.glob(os.path.join(out_dir, '**', '*'), recursive=True)):
                if os.path.splitext(img_file)[1].lower() in _IMG_EXT:
                    try:
                        with open(img_file, 'rb') as f:
                            images_dict[os.path.basename(img_file)] = base64.b64encode(f.read()).decode()
                    except Exception:
                        pass
            _fix_mislabelled_figures(images_dict, convert_path)
            return markdown, images_dict, 'marker'

    used = {'precise': False}   # the mode the last local marker run used

    def _convert():
        return _convert_with_processor(_try_local, _try_datalab)

    result = _convert()
    if result is not None:
        expected = _pdf_text_words(pdf_path)
        got = len(result[0].split())
        if expected and expected > 500 and got < expected * INCOMPLETE_RATIO:
            # Try another route instead of the same one again: what trips up one usually converts with
            # another (e.g. full-page OCR losing every page after a merged-in cover page)
            others = []
            if result[2] == 'marker' and used['precise']:
                others.append(('local marker without full-page OCR', lambda: _try_local(precise=False)))
            if result[2] == 'marker' and PDF_PROCESSOR not in ('local', 'local_first'):
                others.append(('Datalab', _try_datalab))
            if result[2] == 'datalab' and PDF_PROCESSOR != 'datalab':
                others.append(('local marker', _try_local))
            for name, attempt in others:
                print(f'Conversion looks incomplete ({got} of about {expected} words) — trying {name}...', file=sys.stderr)
                retry = attempt()
                if retry is not None and len(retry[0].split()) > got:
                    result, got = retry, len(retry[0].split())
                if got >= expected * INCOMPLETE_RATIO:
                    break
            if got < expected * EMPTY_RATIO:
                print(f'PDF conversion failed: only {got} of about {expected} words came through, so nothing '
                      'is saved. Try again later or convert the PDF another way.', file=sys.stderr)
                return '', {}, ''
            if got < expected * INCOMPLETE_RATIO:
                print(f'WARNING: conversion looks incomplete ({got} of about {expected} words in the PDF\'s '
                      'text layer); check the note against the PDF.', file=sys.stderr)

    if result is None:
        if not (PDF_PROCESSOR == 'local_first' and _marker_available()):
            print(
                'PDF conversion failed. For local marker install uv (brew install uv), or: pipx install marker-pdf\n'
                'Or set DATALAB_API_KEY (defuddle.py settings or your keys file).',
                file=sys.stderr
            )
        return '', {}, ''

    markdown, images, method = result
    markdown = pdf_clean._clean_pdf_markdown(markdown, images, pdf_path)
    missing = _missing_equations(pdf_path, markdown)
    if missing:
        print(f'WARNING: equation{"s" if len(missing) > 1 else ""} {_number_ranges(missing)} from the PDF '
              'missing in the note (part of the text may be lost there); check it against the PDF.', file=sys.stderr)
    markdown, corrected = pdf_clean.correct_code_from_pdf(markdown, pdf_path)
    if corrected:
        print(f'Corrected {corrected} code line{"s" if corrected > 1 else ""} OCR misread (l/1, O/0, quotes), '
              'from the PDF text', file=sys.stderr)
    markdown, repaired = pdf_clean.repair_split_code(markdown, pdf_path)
    markdown, restored = pdf_clean.restore_listings(markdown, pdf_path)
    if restored:                                  # restored listings can leave a split next to them
        markdown, more = pdf_clean.repair_split_code(markdown, pdf_path)
        repaired += more
    if restored:
        print(f'Restored {restored} code listing{"s" if restored > 1 else ""} the conversion lost or broke, from the PDF',
              file=sys.stderr)
    if repaired:
        print(f'Rebuilt {repaired} code listing{"s" if repaired > 1 else ""} split at a docstring, from the PDF', file=sys.stderr)
    offset = int(state.page_range.split('-')[0]) - 1 if state.page_range else 0      # pages of the whole PDF
    for first, last in pdf_clean.missing_pages(pdf_path, markdown):
        print(f'WARNING: PDF pages {first + offset}–{last + offset} seem to be missing from the note (the '
              f'conversion may have stopped or skipped them); convert just those with --pages '
              f'{first + offset}-{last + offset} and merge them in.', file=sys.stderr)
    missing = _missing_appendices(pdf_path, markdown)
    if missing:
        print(f'WARNING: {", ".join(missing)} from the PDF missing in the note (no heading for '
              f'{"it" if len(missing) == 1 else "them"}); check it against the PDF.', file=sys.stderr)
    return markdown, images, method


# marker asks the LLM for JSON with LaTeX in it, and the model sometimes writes a single backslash:
# '\tag', '\tau', '\text', '\nu', '\frac', '\beta', '\rho' are then valid JSON escapes (tab, newline,
# form feed, backspace, return) and the formula silently loses them; other commands ('\alpha')
# are invalid JSON, and marker retries or drops the block. Repaired before marker parses the reply.
with open(programs.helper('marker_json_fix.py'), encoding='utf-8') as _f:
    _MARKER_JSON_FIX = _f.read()

# marker runs in an environment uv builds (and keeps in its cache) on any Python new enough for
# it, so no Python update can break it (a pipx install stays tied to the Python it was made with)
# marker-pdf 2.0.0: the version marker_json_fix.py is written for; six: marker imports it but only
# got it through markdownify, whose newer versions dropped it; torch 2.16 dropped torch.jit.script,
# which surya (marker's OCR) uses
MARKER_PACKAGES   = ['marker-pdf==2.0.0', 'six', 'torch<2.16']
MARKER_MIN_PYTHON = (3, 10)              # marker-pdf's requires-python
_MARKER_PYTHON    = []                   # the environment's python once found: [path or None]


def _marker_available():
    return bool(shutil.which('uv') or shutil.which('marker_single'))


def _marker_pythons():
    """The Pythons to build marker's environment on, in order: the system's own (macOS's
    /usr/bin/python3) when it is new enough, then the others newest first; last a version
    request, so uv downloads a Python when none is installed."""
    try:
        r = subprocess.run(['uv', 'python', 'list', '--only-installed', '--output-format', 'json'],
                           capture_output=True, text=True, encoding='utf-8', timeout=60)
        found = json.loads(r.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        found = []
    ok, seen = [], set()
    for p in found:
        v = p.get('version_parts') or {}
        version = (v.get('major', 0), v.get('minor', 0), v.get('patch', 0))
        if (p.get('implementation') == 'cpython' and p.get('variant') == 'default' and p.get('path')
                and version[:2] >= MARKER_MIN_PYTHON and version not in seen):
            seen.add(version)
            ok.append((not p['path'].startswith('/usr/bin/'), tuple(-x for x in version), p['path']))
    return [path for *_, path in sorted(ok)] + ['>=%d.%d' % MARKER_MIN_PYTHON]


def _marker_python():
    """The python of marker's environment, built by uv on the first Python that works (see
    _marker_pythons; marker and its models' code must import, so a package without wheels for a
    Python, or one that breaks on it, moves on to the next); without uv, the pipx install's
    (marker_single's first line). None when neither works. Found once per run."""
    if _MARKER_PYTHON:
        return _MARKER_PYTHON[0]
    python = None
    if shutil.which('uv'):
        pythons = _marker_pythons()
        # first from what uv already has (no network, quick, silent); only when that fails does uv
        # download, and then it is said, once
        for online in (False, True):
            if online:
                print('marker: setting up its packages through uv (the first time downloads about 2 GB)...',
                      file=sys.stderr, flush=True)
            for want in pythons:
                try:
                    cmd = ['uv', 'run', '--no-project', '--quiet', *([] if online else ['--offline']),
                           *[x for pkg in MARKER_PACKAGES for x in ('--with', pkg)], '--python', want,
                           'python', '-c', 'import marker.models, marker.scripts.convert_single as m; print(m.__file__)']
                    r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=3600)
                except (OSError, subprocess.SubprocessError) as e:
                    r = subprocess.CompletedProcess([], 1, '', str(e))
                if r.returncode == 0 and (python := _marker_env_python(r.stdout.strip())):
                    break
                if online:
                    why = ([l for l in r.stderr.splitlines() if l.strip()] or ['no message'])[-1]
                    print(f'marker: no environment with Python {want} ({why})', file=sys.stderr)
            if python:
                break
    if python is None and (exe := shutil.which('marker_single')):
        try:
            with open(exe, encoding='utf-8') as f:
                first = f.readline()[2:].split()[0]
            python = first if os.path.exists(first) else None
        except (OSError, IndexError):
            pass
    _MARKER_PYTHON.append(python)
    return python


def _marker_env_python(path):
    """The python of the environment marker is installed in, from marker's convert_single.py:
    uv's cached environment with the packages (uv run's own environment is a temporary one,
    deleted when it exits). None when it isn't there."""
    site = os.path.dirname(os.path.dirname(os.path.dirname(path)))   # …/site-packages
    if os.name == 'nt':   # env\Lib\site-packages, env\Scripts\python.exe
        python = os.path.join(os.path.dirname(os.path.dirname(site)), 'Scripts', 'python.exe')
    else:                 # env/lib/python3.x/site-packages, env/bin/python
        python = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(site))), 'bin', 'python')
    return python if path and os.path.exists(python) else None


def _marker_cmd(python, args):
    """marker_single's command on that python, with the JSON repair above loaded first."""
    fix_dir = os.path.expanduser('~/.cache/defuddle/marker')
    os.makedirs(fix_dir, exist_ok=True)
    with open(os.path.join(fix_dir, 'defuddle_marker_fix.py'), 'w', encoding='utf-8', newline='\n') as f:
        f.write(_MARKER_JSON_FIX)
    boot = (f'import sys; sys.path.insert(0, {fix_dir!r}); import defuddle_marker_fix; '
            'from marker.scripts.convert_single import convert_single_cli; '
            'sys.argv[0] = "marker_single"; sys.exit(convert_single_cli())')
    return [python, '-c', boot, *args]


def _run_marker(cmd):
    """Run marker and show that it is working: its progress bars as short lines ('marker:
    Recognizing Text 120/360 (30%)', once per 10% per step) when it draws any, and a line
    every 5 minutes. Returns a CompletedProcess whose stderr holds marker's last lines."""
    # One marker at a time: each loads its own models (several GB) and all share one GPU, so
    # parallel links wait here while their other steps (downloads, metadata, images) go on
    lock = None
    try:
        lock = open(os.path.join(os.path.expanduser('~/.cache/defuddle'), 'marker.lock'), 'w')
        if not files.try_lock(lock):
            print('marker: waiting for another conversion to finish...', file=sys.stderr, flush=True)
            had_slot = bool(jobs._SLOT)
            jobs._release_slot()   # waiting isn't converting: other runs (a web page) can use the slot meanwhile
            files.lock(lock)
            if had_slot:
                jobs._processing_slot()
    except OSError:   # no cache folder: run without waiting
        pass
    jobs._wait_for_memory('marker run')
    env = {**os.environ, **({k: str(MARKER_THREADS) for k in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS')}
                            if MARKER_THREADS else {})}
    nice = (lambda: os.nice(MARKER_NICE)) if MARKER_NICE and hasattr(os, 'nice') else None
    # marker only draws progress bars on a terminal, so give it a pseudo-terminal where possible
    master = None
    if os.name != 'nt':
        import pty
        master, slave = pty.openpty()
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=slave, env=env, preexec_fn=nice)
        os.close(slave)
        read = lambda: os.read(master, 4096)
    else:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
        read = lambda: p.stderr.read1(4096)
    tail, shown, buf, start = [], {}, b'', time.time()
    latest = {}   # the step marker is on and its count: ('OCR pages', '116/464')

    # Progress bars show only every 10%, so also say every 5 minutes that it is still working
    import threading
    done = threading.Event()
    pdf = next((a for a in cmd if a.lower().endswith('.pdf')), None)
    pages = (re.search(r'^Pages:\s+(\d+)', subprocess.run(['pdfinfo', pdf], capture_output=True, text=True).stdout, re.M)
             if pdf and shutil.which('pdfinfo') else None)
    pages = f', {pages.group(1)} pages' if pages else ''

    def heartbeat():
        while not done.wait(300):
            step = f'; {latest["step"]} {latest["count"]}' if latest else ''
            print(f'marker: still converting ({int((time.time() - start) // 60)} min so far{pages}{step})',
                  file=sys.stderr, flush=True)
    threading.Thread(target=heartbeat, daemon=True).start()

    def handle(line):
        line = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', line).strip()   # terminal control codes
        if not line:
            return
        tail.append(line)
        del tail[:-20]
        # without a known terminal width tqdm leaves out the bar: 'OCR pages:  30% 17/56 [00:05<…]'
        m = re.match(r'(.+?):\s+(\d+)%(?:\|.*?\|)?\s*(\d+)/(\d+)', line)
        if m:
            step, pct = m.group(1).strip(), int(m.group(2))
            latest.update(step=step, count=f'{m.group(3)}/{m.group(4)} ({pct}%)')
            if shown.get(step) != pct // 10:
                shown[step] = pct // 10
                print(f'marker: {step} {m.group(3)}/{m.group(4)} ({pct}%)', file=sys.stderr, flush=True)

    while True:
        try:
            chunk = read()
        except OSError:   # the pseudo-terminal closes when marker exits
            break
        if not chunk:
            break
        buf += chunk
        *lines, buf = re.split(rb'[\r\n]', buf)   # tqdm redraws its bar with \r
        for line in lines:
            handle(line.decode('utf-8', 'replace'))
        if MARKER_TIMEOUT and time.time() - start > MARKER_TIMEOUT * 3600:
            p.kill()
            break
    handle(buf.decode('utf-8', 'replace'))
    p.wait()
    done.set()
    if master is not None:
        os.close(master)
    if lock:
        lock.close()   # releases the lock for the next link
    return subprocess.CompletedProcess(cmd, p.returncode, '', '\n'.join(tail))


# A converted PDF normally has 85–125% of the words in the PDF's own text layer; much less
# means part of it was lost (e.g. a conversion that stopped partway through)

INCOMPLETE_RATIO = 0.7
EMPTY_RATIO      = 0.05   # less than this is a failed conversion: no note is saved

def _missing_equations(path, md):
    """Equation numbers printed in the PDF (a '(12)' on its own line of the text layer) that no
    display equation in the markdown carries. Catches parts lost in the middle of a document."""
    if not shutil.which('pdftotext'):
        return []
    try:
        text = subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True,
                              errors='replace', timeout=300).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    in_pdf = {int(n) for n in re.findall(r'^\s*\((\d{1,3})\)\s*$', text, re.M)}
    if len(in_pdf) < 3:
        return []
    eqs = ' '.join(pdf_clean._display_equations(md))
    in_md = {int(a or b) for a, b in re.findall(r'\((\d{1,3})\)|\\tag\{(\d{1,3})\}', eqs)}
    return sorted(in_pdf - in_md)

def _missing_appendices(path, md):
    """Appendix titles in the PDF ('Appendix A. ...' starting a line of the text layer) that no
    heading in the markdown names, e.g. ['Appendix A']. Catches short appendices that the word
    count and equation checks don't notice."""
    if not shutil.which('pdftotext'):
        return []
    try:
        text = subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True,
                              errors='replace', timeout=300).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    in_pdf = dict.fromkeys(re.findall(r'^\s*Appendix ([A-Z]|\d{1,2})[.:]\s+[A-Z]', text, re.M))
    in_md = set(re.findall(r'^#{1,6}\s+[*_]*Appendix ([A-Z]|\d{1,2})\b', md, re.M))
    return [f'Appendix {a}' for a in in_pdf if a not in in_md]

def _number_ranges(nums):
    """[3, 4, 5, 9] -> '(3)–(5), (9)'."""
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(f'({nums[i]})' if i == j else f'({nums[i]})–({nums[j]})')
        i = j + 1
    return ', '.join(out)

# Fonts that set formulas (TeX's CMMI/CMSY/MSBM…, Latin Modern Math, Word's Cambria Math, publishers'
# AdvMT/MTMI/TeX-…MI sets, Symbol), OCR text layers, and font names that say nothing (AdvP4C4E46, F1, T3)
_MATH_FONT = re.compile(r'CM(?:MI|SY|EX|BSY|MIB)\d|MSBM|MSAM|EU[FSRX]M|RSFS|Math|_(?:MI|SY|EX)$|TeX-\w*(?:MI|SY|EX)\b'
                        r'|AdvMT|AdvPi|MT(?:MI|SY|EX)|Euclid|STIX|XITS|Asana|Symbol', re.I)
_OCR_FONT = re.compile(r'OCR|GlyphLess|Tesseract', re.I)
_OPAQUE_FONT = re.compile(r'AdvP[0-9A-F]{4,}|[A-Z]{1,2}\d+(?:_\d+)?$|Type3', re.I)
_MATH_CHARS = re.compile('[\u0391-\u03a9\u03b1-\u03c9\u2200-\u22ff\u221a\u221e]')


def _pdf_scanned_share(path):
    """Share of the pages whose images together cover most of the page (a scan, perhaps cut into
    strips, perhaps with an invisible text layer on top as on JSTOR), from pdfimages' sizes and
    resolutions."""
    try:
        info = subprocess.run(['pdfinfo', path], capture_output=True, text=True, timeout=60).stdout
        w, h = map(float, re.search(r'^Page size:\s+([\d.]+) x ([\d.]+)', info, re.M).groups())
        pages = int(re.search(r'^Pages:\s+(\d+)', info, re.M).group(1))
        rows = subprocess.run(['pdfimages', '-list', path], capture_output=True, text=True, timeout=120).stdout.splitlines()[2:]
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return 0.0
    covered = {}   # page -> area its images cover, in points²
    for r in rows:
        c = r.split()
        try:
            page, iw, ih, xppi, yppi = int(c[0]), int(c[3]), int(c[4]), float(c[12]), float(c[13])
        except (IndexError, ValueError):
            continue
        if xppi and yppi:
            covered[page] = covered.get(page, 0) + (iw / xppi * 72) * (ih / yppi * 72)
    return sum(a >= 0.6 * w * h for a in covered.values()) / pages if pages else 0.0


def _jpeg_components(data):
    """The number of colour components in a JPEG's frame header (SOF), or None."""
    i = 2
    while i + 9 < len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return data[i + 9]
        i += 2 + int.from_bytes(data[i + 2:i + 4], 'big')
    return None


def _mislabelled_jpegs(path):
    """{page: [JPEG bytes]} for photos whose PDF colour space has a different number of components
    than the JPEG itself (an RGB JPEG labelled as CMYK): every renderer trusts the label and draws
    black or a striped picture repeated side by side, while the JPEG on its own is fine."""
    try:
        rows = subprocess.run(['pdfimages', '-list', path], capture_output=True, text=True, timeout=120).stdout.splitlines()[2:]
    except (OSError, subprocess.SubprocessError):
        return {}
    suspects = {}   # page -> [(num, comp)]
    for r in rows:
        c = r.split()
        if len(c) > 8 and c[2] == 'image' and c[8] == 'jpeg' and c[6].isdigit():
            suspects.setdefault(int(c[0]), []).append((int(c[1]), int(c[6])))
    found = {}
    with tempfile.TemporaryDirectory() as tmp:
        for page, images in suspects.items():
            subprocess.run(['pdfimages', '-f', str(page), '-l', str(page), '-j', '-p', path, os.path.join(tmp, 'i')],
                           capture_output=True, timeout=120)
            for num, comp in images:
                p = os.path.join(tmp, f'i-{page:03d}-{num:03d}.jpg')
                if os.path.exists(p):
                    with open(p, 'rb') as f:
                        data = f.read()
                    if _jpeg_components(data) not in (None, comp):
                        found.setdefault(page, []).append(data)
    return found


def _fix_mislabelled_figures(images_dict, path):
    """Marker's figures of the photos _mislabelled_jpegs finds, replaced by the JPEGs themselves (when a
    page has as many marker pictures as such photos, matched in order)."""
    for page, jpegs in _mislabelled_jpegs(path).items():
        names = sorted((n for n in images_dict if re.match(rf'_page_{page - 1}_(?:Picture|Figure)_\d+\.', n)),
                       key=lambda n: int(re.search(r'_(\d+)\.\w+$', n).group(1)))
        if len(names) == len(jpegs):
            for name, data in zip(names, jpegs):
                images_dict[name] = base64.b64encode(data).decode()
                print(f'figure {name}: the PDF mislabels its colours, used the photo itself', file=sys.stderr)


def _pdf_needs_precise(path):
    """Whether marker should read this PDF with full-page OCR (MARKER_PRECISE = 'auto'), and why.
    Full-page OCR is what lets marker find inline math (it re-reads only lines OCR marked as math),
    but it costs time and can garble code. So only a PDF that clearly has no math gets the quick
    mode: a native text layer (not a scan), no formula fonts, no math characters, no fonts that hide
    their names."""
    try:
        fonts = subprocess.run(['pdffonts', path], capture_output=True, text=True, timeout=60).stdout.splitlines()[2:]
        text = subprocess.run(['pdftotext', path, '-'], capture_output=True, text=True, timeout=120).stdout
        pages = int(re.search(r'^Pages:\s+(\d+)', subprocess.run(['pdfinfo', path], capture_output=True, text=True,
                                                                  timeout=60).stdout, re.M).group(1))
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return True, 'PDF could not be checked'
    names = [re.sub(r'^[A-Z]{6}\+', '', f.split()[0]) for f in fonts if f.split()]
    if len(text.split()) < 50 * pages:
        return True, 'little or no text layer'
    if _pdf_scanned_share(path) >= 0.5:
        return True, 'scanned pages (an image per page under the text)'
    if any(_OCR_FONT.search(n) for n in names):
        return True, 'text layer from an earlier OCR'
    if (math := sorted({n for n in names if _MATH_FONT.search(n)})):
        return True, f'formula fonts ({", ".join(math[:3])})'
    if len(_MATH_CHARS.findall(text)) >= 0.5 * pages:
        return True, 'math characters in the text'
    if any(_OPAQUE_FONT.fullmatch(n) or _OPAQUE_FONT.match(n) for n in names):
        return True, 'font names that hide what they are'
    return False, 'no math found, native text layer'


def _pdf_text_words(path):
    """Word count of a PDF's text layer (pdftotext), or None when it has none or pdftotext is missing."""
    if not shutil.which('pdftotext'):
        return None
    try:
        text = subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True,
                              errors='replace', timeout=300).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return len(text.split()) or None


def _convert_with_processor(_try_local, _try_datalab):
    """Run the PDF processors in PDF_PROCESSOR order; the first result, or None."""
    if PDF_PROCESSOR == 'local':
        result = _try_local()
    elif PDF_PROCESSOR == 'datalab':
        result = _try_datalab()
    elif PDF_PROCESSOR == 'local_first':
        if not _marker_available():
            print('Local marker not installed — using Datalab...', file=sys.stderr)
            return _try_datalab()
        result = _try_local()
        if result is None:
            # Datalab costs money: never instead of a marker run that failed, unasked
            print('marker failed; not falling back to Datalab (paid). Run it again, or use Datalab '
                  "for this PDF with PDF_PROCESSOR = 'datalab' in defuddle.py.", file=sys.stderr)
    else:  # datalab_first
        result = _try_datalab()
        if result is None:
            print('Datalab unavailable — falling back to local marker...', file=sys.stderr)
            result = _try_local()
    return result


def _drop_duplicate_images(md, images):
    """Remove an image that directly follows a nearly identical one: PDF converters sometimes detect
    one figure twice, with slightly different crops. A figure repeated later on is left alone."""
    out, pos, prev_end, prev_pixels = [], 0, None, None
    for m in re.finditer(r'!\[[^\]]*\]\(([^)\s]+)\)', md):
        raw = page_images._find_image(images, m.group(1))
        try:
            pixels = imaging._thumbnail_pixels(base64.b64decode(raw.split(',', 1)[1] if ',' in raw else raw)) if raw else None
        except Exception:
            pixels = None
        if (pixels and prev_pixels and len(pixels) == len(prev_pixels) and not md[prev_end:m.start()].strip()
                and sum(abs(a - b) for a, b in zip(pixels, prev_pixels)) / len(pixels) < DUPLICATE_IMAGE_DIFF):
            out.append(md[pos:prev_end])
            pos, prev_end = m.end(), m.end()
            continue
        prev_end, prev_pixels = m.end(), pixels
    return ''.join(out) + md[pos:]

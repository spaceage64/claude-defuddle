"""Running links: processing slots shared by all runs, memory, batches."""

import os, re, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from lib.config import SCRIPT, BROWSER_WAIT, FETCH_JOBS, MIN_FREE_MEMORY, PARALLEL_JOBS
from lib import files, paper_note
from lib.web import ladder


METHODS = tuple(ladder.STEPS) + ('native', 'native-md', 'native-page')   # the ladder's steps; native* = browser (older name)
# Options that can differ per link: (option, args attribute, allowed values or None)
PER_LINK = (('--filename', 'filename', None), ('--method', 'method', METHODS), ('--doi', 'doi', None),
            ('--pages', 'pages', None), ('--as', 'as_type', ('doc', 'paper', 'book')), ('--source', 'source', None))


_SLOT = None   # this process's processing slot: an open file it holds a lock on


def _processing_slot():
    """Wait for one of the PARALLEL_JOBS processing slots before the heavy work, then for enough
    free memory (MIN_FREE_MEMORY). The slots are shared by every defuddle run on this computer, so
    batches started one after another, and single links, still convert PARALLEL_JOBS at a time.
    Links in a batch all start at once to fetch their paper or page (browser tabs open at the start)
    and only then take a slot."""
    global _SLOT
    if _SLOT:
        return
    try:
        folder = os.path.join(os.path.expanduser('~/.cache/defuddle'), 'slots')
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = None
    told = False
    while folder and not _SLOT:
        for i in range(max(1, PARALLEL_JOBS)):
            f = open(os.path.join(folder, f'slot-{i}'), 'w')
            if files.try_lock(f):
                _SLOT = f   # held until this process ends or _release_slot
                break
            f.close()
        else:
            if not told:
                print('Waiting for a free processing slot (other defuddle runs are converting)...',
                      file=sys.stderr, flush=True)
                told = True
            time.sleep(2)
    _wait_for_memory()


def _release_slot():
    """Give this process's processing slot back (e.g. while it waits for a browser download)."""
    global _SLOT
    if _SLOT:
        _SLOT.close()   # closing the file drops its lock
        _SLOT = None


def wait_for_user(every=2):
    """While the user does something in their browser (pass a check, let a page load, save it):
    lets go of the processing slot (no converting while waiting), then yields the seconds waited
    every `every` s, until BROWSER_WAIT s have passed (0: no limit)."""
    _release_slot()
    start = time.time()
    while not BROWSER_WAIT or time.time() < start + BROWSER_WAIT:
        time.sleep(every)
        yield time.time() - start


def _free_memory_percent():
    """Share of the computer's memory that is free for new work, in %, or None when unknown."""
    try:
        if sys.platform == 'darwin':   # the figure macOS's memory pressure is based on
            out = subprocess.run(['sysctl', '-n', 'kern.memorystatus_level'], capture_output=True,
                                 text=True, timeout=5).stdout
            return int(out.strip())
        with open('/proc/meminfo') as f:
            info = {k: int(v.split()[0]) for k, v in (line.split(':', 1) for line in f)}
        return 100 * info['MemAvailable'] // info['MemTotal']
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return None


def _wait_for_memory(what='conversion'):
    """Wait until MIN_FREE_MEMORY % of memory is free, so heavy work doesn't push the computer into
    swap. Says so once, and every 5 minutes while it keeps waiting."""
    if not MIN_FREE_MEMORY:
        return
    start, said = time.time(), None
    while (free := _free_memory_percent()) is not None and free < MIN_FREE_MEMORY:
        minutes = int((time.time() - start) // 300) * 5
        if said != minutes:
            print(f'Waiting for free memory before the {what}: {free}% free, {MIN_FREE_MEMORY}% needed'
                  + (f' ({minutes} min so far)' if minutes else '') + '...', file=sys.stderr, flush=True)
            said = minutes
        time.sleep(10)


def run_batch(urls, argv, per_link=None):
    """Process several links, each in its own defuddle process: up to FETCH_JOBS start at once and
    fetch their paper or page (so browser tabs for PDFs to save open at the start), and the
    converting runs PARALLEL_JOBS at a time over all defuddle runs (_processing_slot).
    per_link: {option: values} for the PER_LINK options, one value for every link or one per link.
    Progress lines are prefixed with the link's number; each link's output follows when it is done."""
    per_link = per_link or {}
    own_opts = ('--url',) + tuple(opt for opt, _, _ in PER_LINK)
    rest, skip = [], False
    for a in argv:
        if skip:
            skip = False
        elif a in own_opts:
            skip = True
        elif not a.startswith(tuple(o + '=' for o in own_opts)) and paper_note.doi_link(a) not in urls:
            rest.append(a)   # (a plain DOI is in urls as its doi.org link)
    print(f'Processing {len(urls)} links: fetching all at once, converting {PARALLEL_JOBS} at a time...',
          file=sys.stderr, flush=True)
    env = {**os.environ, 'DEFUDDLE_BATCH_START': str(time.time()), 'DEFUDDLE_BATCH_CHILD': '1'}

    opened, lock = [], threading.Lock()   # DOIs whose page a link opened in the browser
    def one(n, url):
        with tempfile.TemporaryFile('w+', encoding='utf-8') as out:
            own = [x for opt, vals in per_link.items() if vals and (v := vals[n - 1 if len(vals) > 1 else 0])
                   for x in (opt, v)]
            p = subprocess.Popen([sys.executable, SCRIPT, url] + rest + own,
                                 stdout=out, stderr=subprocess.PIPE, text=True, env=env)
            assert p.stderr   # set by stderr=PIPE
            for line in p.stderr:
                print(f'[{n}] {line}', end='', file=sys.stderr, flush=True)
                if m := re.match(r'Browser opened for DOI (\S+)', line):
                    with lock:   # one line with every page opened so far, for whoever relays it
                        opened.append(m.group(1))
                        k = len(opened)
                        print(f'Browser: {k} page{"s" if k > 1 else ""} opened, for DOI{"s" if k > 1 else ""} '
                              f'{", ".join(opened)} — save the PDF{"s" if k > 1 else ""} to your Downloads folder.',
                              file=sys.stderr, flush=True)
            p.wait()
            out.seek(0)
            return p.returncode, out.read()

    with ThreadPoolExecutor(max(1, FETCH_JOBS, PARALLEL_JOBS)) as ex:
        futures = [ex.submit(one, n, u) for n, u in enumerate(urls, 1)]
        codes = []
        for n, (url, fut) in enumerate(zip(urls, futures), 1):
            code, out = fut.result()
            codes.append(code)
            print(f'\n=== [{n}] {url}{"" if code == 0 else f" (failed, exit {code})"} ===')
            print(out.strip())
    return 0 if all(c == 0 for c in codes) else 1


# ── Books ─────────────────────────────────────────────────────────────────────
# A book converts like a long paper, but its structure needs more: parts and chapters (from the PDF's
# bookmarks), sections with their pages (from the printed table of contents), code listings and
# exercises that marker turns into headings, and the printed contents itself, which becomes tables.

_BOOK_OUTLINE = '''
import sys, json, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
doc = pymupdf.open(sys.argv[1])
print(json.dumps({'pages': doc.page_count, 'outline': [[l, t, p] for l, t, p in doc.get_toc()]}))
'''


def in_background(fn, *args, **kwargs):
    """Start fn(*args, **kwargs) in a thread and return its Future (.result() waits for it).
    Used to run the filename AI call while the note is being built."""
    ex = ThreadPoolExecutor(1)
    future = ex.submit(fn, *args, **kwargs)
    ex.shutdown(wait=False)
    return future

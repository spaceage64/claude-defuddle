"""Safari (macOS): its cache, and the hidden window that loads a link."""

import glob, json, os, subprocess, sys, tempfile, time
from urllib.parse import urlparse
from lib.config import SAFARI_LOAD
from lib import files, jobs, programs, state
from lib.web import bpc, checks, http, links, parse


# Safari's (WebKit's) disk cache: one record per resource, named by a hash of its key, under
# Records/<partition>/Resource/. A record holds the key (type 'Resource', then the URL, each a string:
# 4-byte length, 1 byte 8-bit flag, the characters), the response (URL, MIME type, 8-byte content
# length, headers) and the body at its end; a larger body sits beside it in <record>-blob.
SAFARI_CACHES = ['~/Library/Containers/com.apple.Safari/Data/Library/Caches/com.apple.Safari/WebKitCache',
                 '~/Library/Caches/com.apple.Safari/WebKitCache']


def _webkit_string(d, i):
    """(string, end) of the WebKit-encoded string at d[i], or (None, i)."""
    n = int.from_bytes(d[i:i + 4], 'little')
    if n == 0xFFFFFFFF or i + 5 + n > len(d):
        return None, i
    eight_bit = d[i + 4]
    end = i + 5 + (n if eight_bit else 2 * n)
    return d[i + 5:end].decode('latin-1' if eight_bit else 'utf-16-le', errors='replace'), end


def _cache_key(url):
    """url as the cache is searched by: without its scheme, www., trailing slash and fragment."""
    p = urlparse(url)
    return p.netloc.lower().removeprefix('www.'), p.path.rstrip('/'), p.query


def browser_cache(urls):
    """{url: bytes} of the urls that Safari has in its cache (macOS): a page the user just opened,
    or its images, that the site refuses to scripts."""
    want = {_cache_key(u): u for u in urls}
    return cache_bodies(lambda url: want.get(_cache_key(url)))


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def cache_bodies(asked_for, since=0):
    """{asked: bytes} of the resources in Safari's cache whose URL asked_for(url) names as asked
    (None: not wanted); of two, the newer. since: only records written since then (a time)."""
    found = {}
    records = [(_mtime(f), f) for c in SAFARI_CACHES for f in glob.glob(os.path.join(
        os.path.expanduser(c), 'Version *', 'Records', '*', 'Resource', '*')) if not f.endswith('-blob')]
    for _, path in sorted((r for r in records if r[0] >= since), key=lambda r: r[0]):   # newest wins
        try:
            with open(path, 'rb') as f:
                d = f.read()
            i = d.find(b'Resource')
            url, end = _webkit_string(d, i + len(b'Resource')) if i >= 0 else (None, 0)
            asked = asked_for(url) if url else None
            if not asked:
                continue
            if os.path.exists(path + '-blob'):
                with open(path + '-blob', 'rb') as f:
                    found[asked] = f.read()
                continue
            # Inline body: the last <content length> bytes, after the response's URL and MIME type
            j = d.find(url.encode('latin-1', errors='replace'), end)
            _, j = _webkit_string(d, j - 5) if j >= 5 else (None, 0)
            _, j = _webkit_string(d, j) if j else (None, 0)
            size = int.from_bytes(d[j:j + 8], 'little', signed=True) if j else 0
            if 0 < size < len(d):
                found[asked] = d[-size:]
        except OSError:
            continue
    return found


# SAFARI_LOAD: Safari, driven by AppleScript (osascript -, then: mode, url, its site, more; the modes
# load, state, read and close are described in the script).
# A page's state (_SAFARI_STATE_JS): 'loading', 'check' (one of _BLOCK_PAGES a person can pass) or
# 'loaded' (what it is, Python decides: blocked(), usable()). Loaded means complete; a page that is still
# loading something after 60 s (an ad, a tracker) but has its HTML (interactive) counts then too.
_SAFARI_STATE_JS = """(function () {
  if (!/^http/.test(location.protocol) || document.readyState == 'loading' ||
      (document.readyState != 'complete' && !window.defuddleLate)) return 'loading';
  var html = document.documentElement.outerHTML.slice(0, 30000);
  return CHECKS.some(function (c) { return new RegExp(c, 'i').test(html) }) ? 'check' : 'loaded';
})()""".replace('CHECKS', json.dumps([p.pattern.decode() for p, _, person in checks._BLOCK_PAGES if person]))
# The AppleScript: helpers/hidden_safari_window.applescript, given to osascript on stdin with STATE_JS
# filled in.
with open(programs.helper('hidden_safari_window.applescript'), encoding='utf-8') as _f:
    _SAFARI_SCRIPT = _f.read().replace('STATE_JS', _SAFARI_STATE_JS.replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' '))
_SAFARI_WINDOW = os.path.join(tempfile.gettempdir(), 'defuddle-safari-window')   # its id, between runs


def _safari(mode, url, *more, timeout=60):
    """Run _SAFARI_SCRIPT in mode on url: its output, or None (printing why) when it fails."""
    site = links.host(url)
    try:
        r = subprocess.run(['osascript', '-', mode, url, site, *more], input=_SAFARI_SCRIPT,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print('Safari did not finish in time.', file=sys.stderr)
        return None
    if r.returncode:
        why = r.stderr.strip().split('error: ', 1)[-1]
        print(f'Safari could not load it: {why}' + ('\nTurn on Safari > Develop > Allow JavaScript from '
              'Apple Events, or set SAFARI_LOAD = False.' if 'JavaScript' in why else ''), file=sys.stderr)
        return None
    return r.stdout.removesuffix('\n')


def _safari_page(out, state=None):
    """{'state', 'url', 'html'} from a load's or read's output (lines: state, address, page)."""
    s, here, page = (out.split('\n', 2) + ['', ''])[:3]
    return {'state': state or s, 'url': here or '', 'html': page}


def safari_load(url, again=False):
    """SAFARI_LOAD (macOS): load url in a hidden Safari window (see _SAFARI_SCRIPT), once per run
    (again: once more), so that Safari's cache has it and its images. One load at a time (a batch's
    links wait their turn). {'state', 'url', 'html'} (html: the page as shown, for 'ok'), or None."""
    if not (SAFARI_LOAD and sys.platform == 'darwin') or (url in state.safari_loaded and not again):
        return None
    state.safari_loaded.add(url)
    referrer = bpc.bpc_headers(bpc.bpc_rule(url)).get('Referer', '')
    print('Loading it in a hidden Safari window' + (f', coming from {urlparse(referrer).netloc}' if referrer else '')
          + '...', file=sys.stderr, flush=True)
    with open(_SAFARI_WINDOW, 'a+', encoding='utf-8', newline='\n') as f:
        files.lock(f)
        f.seek(0)
        out = _safari('load', url, f.read().strip() or '0', referrer, json.dumps(url), timeout=180)
        if out is None:
            return None
        window, _, out = out.partition('\n')
        f.seek(0)
        f.truncate()
        f.write(window)
    page = state.safari_pages[url] = _safari_page(out)
    return page


def safari_problem(url):
    """Why the page the hidden window got for url isn't the content, for the report: one of
    _BLOCK_PAGES, else its title (e.g. "403 Forbidden"), else 'an empty page'."""
    page = state.safari_pages.get(url) or {}
    shown = page.get('html') or ''
    title = parse.html_title(shown)[:100]
    return checks.blocked(http.Got(200, url, {}, shown.encode())) or (f'"{title}"' if title else 'an empty page')


def safari_check(url):
    """The hidden window showed a human check: open url in a Safari tab for the user and wait
    (BROWSER_WAIT s, 0: no limit) until they pass it, then read it: in the hidden window again
    (the pass is a cookie it shares) and close their tab, else from their tab. The page
    ({'state', 'url', 'html'}), or None when they close the tab or the time is up."""
    print('Safari shows a human check (a captcha, a login): opened it in Safari for you. Pass it and defuddle '
          'goes on by itself; closing the tab skips it.', file=sys.stderr, flush=True)
    subprocess.run(['open', '-a', 'Safari', url], capture_output=True)
    seen = False
    for waited in jobs.wait_for_user():
        state = _safari('state', url, timeout=30)
        if state == 'gone':
            if seen or waited > 30:
                print('Its tab was closed: going on without it.', file=sys.stderr, flush=True)
                return None
            continue
        seen = seen or state is not None
        if state == 'loaded':
            print('Passed: reading it...', file=sys.stderr, flush=True)
            page = safari_load(url, again=True)
            if page and page['state'] != 'check':
                _safari('close', url)
                return page
            out = _safari('read', url, timeout=120)
            return _safari_page(out) if out else None
    print('The human check was not passed in time: going on without it.', file=sys.stderr, flush=True)
    return None


def cache_wait(urls, wait=15, settle=3):
    """{url: bytes} of the urls in Safari's cache, waiting while Safari still writes them after a
    load: until all are there, none came in for settle s (a site may forbid caching), or wait s."""
    found, start = {}, time.time()
    last = start
    while True:
        now = browser_cache(urls)
        if len(now) > len(found):
            found, last = now, time.time()
        if len(found) == len(urls) or time.time() - last >= settle or time.time() - start >= wait:
            return found
        time.sleep(0.5)

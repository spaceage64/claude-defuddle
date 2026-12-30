"""Safari (macOS): its cache, and the hidden window that loads a link."""

import glob, html, json, os, re, subprocess, sys, tempfile, time
from urllib.parse import urlparse
from lib.config import BROWSER_WAIT, SAFARI_LOAD
from lib import jobs
from lib.web import bpc, checks, http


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
    want, found = {_cache_key(u): u for u in urls}, {}
    records = [f for c in SAFARI_CACHES for f in glob.glob(os.path.join(os.path.expanduser(c), 'Version *',
                                                                           'Records', '*', 'Resource', '*'))
               if not f.endswith('-blob')]
    for path in sorted(records, key=lambda f: os.path.getmtime(f) if os.path.exists(f) else 0):   # newest wins
        try:
            with open(path, 'rb') as f:
                d = f.read()
            i = d.find(b'Resource')
            url, end = _webkit_string(d, i + len(b'Resource')) if i >= 0 else (None, 0)
            if not url or _cache_key(url) not in want:
                continue
            asked = want[_cache_key(url)]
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


# SAFARI_LOAD: Safari, driven by AppleScript (osascript -, then: mode, url, its site, more). Modes:
#   load <window> <referrer> <link as JSON>: a tab in defuddle's hidden window (made once per Safari
#     session; 0 = none yet) loads the link, coming from the referrer page when there is one (a bpc
#     rule's: Safari then sends it as a real visitor's browser would); a loaded page is scrolled to its end (lazy images load) and its images waited
#     for; the page is read as shown and the tab closes. Prints the window's id, the page's state,
#     its address and the page.
#   state: the state of the user's own tab on the link's site ('gone' without one)
#   read: that tab scrolled and read like a loaded one, then closed; close: that tab closed
# A page's state (_SAFARI_STATE_JS): 'loading', 'check' (one of _BLOCK_PAGES a person can pass) or
# 'loaded' (what it is, Python decides: blocked(), usable()). Loaded means complete; a page that is still
# loading something after 60 s (an ad, a tracker) but has its HTML (interactive) counts then too.
_SAFARI_STATE_JS = """(function () {
  if (!/^http/.test(location.protocol) || document.readyState == 'loading' ||
      (document.readyState != 'complete' && !window.defuddleLate)) return 'loading';
  var html = document.documentElement.outerHTML.slice(0, 30000);
  return CHECKS.some(function (c) { return new RegExp(c, 'i').test(html) }) ? 'check' : 'loaded';
})()""".replace('CHECKS', json.dumps([p.pattern.decode() for p, _, person in checks._BLOCK_PAGES if person]))
_SAFARI_SCRIPT = r"""
on pageState(t)
	tell application "Safari" to return do JavaScript "STATE_JS" in t
end pageState

-- The state once loaded: 'loaded' at once, 'check' when it stays one for 15 s (Cloudflare's
-- automatic check passes by itself in a few), 'loading' after 60 s (unless its HTML is there)
on waitState(t)
	set s to "loading"
	set checks to 0
	repeat 120 times
		try
			set s to pageState(t)
		end try
		if s is "loaded" then exit repeat
		if s is "check" then
			set checks to checks + 1
			if checks ≥ 30 then exit repeat
		end if
		delay 0.5
	end repeat
	if s is "loading" then
		try
			tell application "Safari" to do JavaScript "window.defuddleLate = true" in t
			set s to pageState(t)
		end try
	end if
	return s
end waitState

on readTab(t)
	tell application "Safari"
		repeat 100 times
			if (do JavaScript "window.scrollBy(0, innerHeight * 0.8); (scrollY + innerHeight + 2 >= document.documentElement.scrollHeight) + ''" in t) is "true" then exit repeat
			delay 0.4
		end repeat
		repeat 20 times
			delay 0.5
			if (do JavaScript "[].every.call(document.images, function (i) { return i.complete }) + ''" in t) is "true" then exit repeat
		end repeat
		return do JavaScript "document.documentElement.outerHTML" in t
	end tell
end readTab

-- The user's newest tab on the site, or missing value (a hidden window's tabs aren't listed)
on findTab(site)
	set found to missing value
	tell application "Safari"
		repeat with w in windows
			try
				repeat with t in tabs of w
					try
						if (URL of t) contains site then set found to contents of t
					end try
				end repeat
			end try
		end repeat
	end tell
	return found
end findTab

on run argv
	set {mode, u, site} to {item 1 of argv, item 2 of argv, item 3 of argv}
	if mode is "load" then
		set wid to (item 4 of argv) as integer
		tell application "Safari"
			if wid is 0 or not (exists window id wid) then
				set wid to 0
			else if visible of window id wid then
				set wid to 0
			end if
			if wid is 0 then
				make new document
				set wid to id of front window
				set visible of window id wid to false
			end if
			set refURL to item 5 of argv
			if refURL is "" then set refURL to u
			set t to make new tab at end of tabs of window id wid with properties {URL:refURL}
		end tell
		try
			if refURL is not u then
				waitState(t)
				tell application "Safari" to do JavaScript "location.href = " & (item 6 of argv) in t
				repeat 40 times
					delay 0.5
					try
						tell application "Safari" to set here to do JavaScript "location.hostname" in t
						if here contains site then exit repeat
					end try
				end repeat
			end if
			set s to waitState(t)
			if s is "loaded" then
				set page to readTab(t)
			else
				set page to ""
				try
					tell application "Safari" to set page to do JavaScript "document.documentElement.outerHTML" in t
				end try
			end if
			tell application "Safari"
				set here to URL of t
				close t
			end tell
		on error e
			tell application "Safari" to close t
			error e
		end try
		return (wid as text) & linefeed & s & linefeed & here & linefeed & page
	end if
	set t to findTab(site)
	if t is missing value then return "gone"
	if mode is "state" then
		try
			return pageState(t)
		on error
			return "loading"
		end try
	end if
	if mode is "read" then
		set page to readTab(t)
		tell application "Safari"
			set here to URL of t
			close t
		end tell
		return "loaded" & linefeed & here & linefeed & page
	end if
	tell application "Safari" to close t
	return "closed"
end run
""".replace('STATE_JS', _SAFARI_STATE_JS.replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' '))
_SAFARI_WINDOW = os.path.join(tempfile.gettempdir(), 'defuddle-safari-window')   # its id, between runs
_SAFARI_LOADED = set()
_SAFARI_PAGES = {}   # url → what the hidden window got for it ({'state', 'url', 'html'})


def _safari(mode, url, *more, timeout=60):
    """Run _SAFARI_SCRIPT in mode on url: its output, or None (printing why) when it fails."""
    site = urlparse(url).netloc.lower().removeprefix('www.')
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
    if not (SAFARI_LOAD and sys.platform == 'darwin') or (url in _SAFARI_LOADED and not again):
        return None
    _SAFARI_LOADED.add(url)
    import fcntl
    referrer = bpc.bpc_headers(bpc.bpc_rule(url)).get('Referer', '')
    print('Loading it in a hidden Safari window' + (f', coming from {urlparse(referrer).netloc}' if referrer else '')
          + '...', file=sys.stderr, flush=True)
    with open(_SAFARI_WINDOW, 'a+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        out = _safari('load', url, f.read().strip() or '0', referrer, json.dumps(url), timeout=180)
        if out is None:
            return None
        window, _, out = out.partition('\n')
        f.seek(0)
        f.truncate()
        f.write(window)
    page = _SAFARI_PAGES[url] = _safari_page(out)
    return page


def safari_problem(url):
    """Why the page the hidden window got for url isn't the content, for the report: one of
    _BLOCK_PAGES, else its title (e.g. "403 Forbidden"), else 'an empty page'."""
    page = _SAFARI_PAGES.get(url) or {}
    shown = page.get('html') or ''
    title = re.search(r'<title[^>]*>\s*([^<]{1,100}?)\s*</title>', shown, re.I)
    return checks.blocked(http._got(200, url, {}, shown.encode())) or (f'"{html.unescape(title.group(1))}"' if title else
                                                         'an empty page')


def safari_check(url):
    """The hidden window showed a human check: open url in a Safari tab for the user and wait
    (BROWSER_WAIT s, 0: no limit) until they pass it, then read it: in the hidden window again
    (the pass is a cookie it shares) and close their tab, else from their tab. The page
    ({'state', 'url', 'html'}), or None when they close the tab or the time is up."""
    print('Safari shows a human check (a captcha, a login): opened it in Safari for you. Pass it and defuddle '
          'goes on by itself; closing the tab skips it.', file=sys.stderr, flush=True)
    jobs._release_slot()   # no converting while waiting for the user
    subprocess.run(['open', '-a', 'Safari', url], capture_output=True)
    start, seen = time.time(), False
    while not BROWSER_WAIT or time.time() < start + BROWSER_WAIT:
        time.sleep(2)
        state = _safari('state', url, timeout=30)
        if state == 'gone':
            if seen or time.time() > start + 30:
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

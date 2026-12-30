"""The fetch ladder: each step in turn until one gives the page."""

import re, shutil, subprocess, sys
from dataclasses import replace
from urllib.parse import quote, unquote, urlparse
from lib.config import BROWSER_UA, CONTACT_EMAIL, CONTACT_NAME, INTERNET_ARCHIVE_API_KEY
from lib import state
from lib.web import archives, article, bpc, checks, compiled, http, imitate, safari, steps


# ─── Getting a link: one ladder for pages and PDFs ────────────────────────────
#
# Every page or PDF defuddle reads comes through ladder(), whatever the link points to: the live
# link fetched like your browser, then like Chrome (Cloudflare checks a copied Safari harder), then
# like Chrome with your contact as the user agent (sites that want scripts to say who they are),
# then as Google's crawler, then the copy in Safari's cache (a page or image the user opened there;
# macOS), then from the archives. Images take the same ladder, with archived copies of the file only. Each answer is checked the same way
# (blocked()); what came back (a PDF, a page) decides what happens next, not the link's ending.
# Each step's answer is an http.Got.

CHROME = ('chrome', 'chrome', '')   # the newest Chrome profile


def contact_agent():
    """'Name email' for sites that ask scripts to say who they are, or '' without an email."""
    return ' '.join(x for x in (CONTACT_NAME, CONTACT_EMAIL) if x) if CONTACT_EMAIL else ''


def _live(browser=None, agent='', headers=None):
    """A live step: a browser's fingerprint (None: yours), the bpc rule's headers, extra headers,
    and agent as the user agent when given; plain curl when uv is missing."""
    def get(url, max_time):
        extra = bpc.bpc_headers(bpc.bpc_rule(url)) | (headers or {}) | ({'User-Agent': agent} if agent else {})
        if shutil.which('uv'):
            return imitate.browser_fetch(url, extra, browser, max_time)
        return http.curl_get(url, {'User-Agent': BROWSER_UA} | extra, max_time)
    return get


def _snapshot(find, raw=True):
    """An archive step: find(url) gives the snapshot URL; raw: read its id_ form, the file as it
    was captured (a page's HTML without the archive's toolbar, or the PDF itself)."""
    def get(url, max_time):
        snapshot = find(url)
        if not snapshot:
            return None
        if not raw:
            got = http.curl_get(snapshot, max_time=max_time)
            return got and replace(got, url=snapshot, archive_url=snapshot)
        raw_url = archives.raw_snapshot(snapshot)
        if 'web.archive.org' not in snapshot:   # keeps the archive's status, so blocked() sees a 429
            got = http.curl_get(raw_url, max_time=max_time)
            return got and replace(got, url=snapshot, archive_url=snapshot)
        body = archives.wayback_get(raw_url)
        return http.Got(200, snapshot, {}, body, archive_url=snapshot) if body else None
    return get


def _cached(url, max_time):
    """The cache step: the copy in Safari's cache of a link the user opened there."""
    body = safari.browser_cache([url]).get(url)
    return http.Got(200, url, {}, body) if body else None


def _common_crawl(url, max_time):
    found = archives.common_crawl_page(url)
    return http.Got(200, url, {'content-type': found[0]}, found[1]) if found else None


# The archives in the order tried: (step, get); the same step name may come twice (a snapshot,
# then a fresh capture). The archive functions are looked up when a step runs (archives imports
# modules that import this one)
ARCHIVE_STEPS = [
    ('wayback',      _snapshot(lambda u: archives.wayback_snapshot(u))),
    ('wayback',      _snapshot(lambda u: archives.wayback_save(u))),
    ('archive-is',   _snapshot(lambda u: archives.archive_is_snapshot(u), raw=False)),
    ('archive-is',   _snapshot(lambda u: archives.archive_is_save(u), raw=False)),
    ('arquivo',      _snapshot(lambda u: archives.arquivo_snapshot(u))),
    ('common-crawl', _common_crawl),
]
# Images: only copies of the file itself that already exist (archive.is keeps pages, not files, and a
# fresh capture per image would take minutes)
IMAGE_ARCHIVE_STEPS = [ARCHIVE_STEPS[0]] + [s for s in ARCHIVE_STEPS if s[0] in ('arquivo', 'common-crawl')]


def ladder_steps(url, archives=True, headers=None):
    """The steps for url, in order: (name, get), where get(url, max_time) gives a Got or None.
    archives: True for ARCHIVE_STEPS, or a list of archive steps; headers: sent by the live steps."""
    order = [('browser', _live(headers=headers))]
    if imitate._browser()[1] != 'chrome' and shutil.which('uv'):
        order.append(('chrome', _live(CHROME, headers=headers)))
    if contact_agent():
        order.append(('contact', _live(CHROME, contact_agent(), headers)))
    order.append(('google', lambda u, t: http.curl_get(u, (headers or {}) | {'User-Agent': GOOGLEBOT_UA}, t)))
    if sys.platform == 'darwin':   # what the user opened in Safari: refused live, but newer than an archive
        order.append(('cache', _cached))
    if isinstance(archives, list):
        order += archives
    elif archives:
        order += ARCHIVE_STEPS
        if bpc.bpc_rule(url).get('archive_is'):   # sites whose bpc rule reads them from archive.is: right after your browser
            order = order[:1] + [s for s in ARCHIVE_STEPS if s[0] == 'archive-is'] + \
                    [s for s in order[1:] if s[0] != 'archive-is']
    return order


def ladder(url, take, archives=True, max_time=25, only=None, headers=None, quiet=False, load=False):
    """Each step in turn (only: just the steps named) until take(got) returns a result, which is
    returned; take returns None to go on. Answers that blocked() refuses never reach take; the
    reasons are kept in state.refused[url] (and printed unless quiet). archives and headers: see
    ladder_steps. load: when no step gave a result, load the link in a hidden Safari window
    (SAFARI_LOAD) and try the cache step once more. Returns None when no step gave a result."""
    refused = state.refused.setdefault(url, [])

    def attempt(name, get):
        try:
            got = get(url, max_time)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            got = None
        if not got:
            return None
        got.via, got.get = name, get
        if why := checks.blocked(got):
            if not quiet:
                print(f'{name}: {why}', file=sys.stderr, flush=True)
            refused.append(f'{name}: {why}')
            return None
        return take(got)

    for name, get in ladder_steps(url, archives, headers):
        if not (only and name not in only) and (result := attempt(name, get)) is not None:
            return result
    if load and (not only or 'cache' in only) and not checks.page_gone(url) and (page := safari.safari_load(url)):
        if page['state'] == 'check':
            page = safari.safari_check(url)
        if page:   # Safari's cache has the file as sent (a PDF), else the page as shown
            if safari.cache_wait([url]) and (result := attempt('cache', _cached)) is not None:
                return result
            if page['state'] == 'loaded':
                return attempt('safari', lambda u, t: http.Got(200, page['url'] or url, {'content-type': 'text/html; charset=utf-8'},
                                                           page['html'].encode()))
    return None




def fetch_pdf(url, path, max_time=60, archives=False, load=False):
    """Download the PDF at url to path through the ladder (archives: also from the archives; load:
    also from a hidden Safari window, see ladder). Returns (content type, file name the server gives it): the Content-Disposition name, else
    the last part of the final URL when it ends in .pdf; ('', '') when no step gave a PDF."""
    got = state.fetched_pdf.pop(url, None)
    if not got and (program := compiled.program()) and (answer := compiled.call(
            program, 'pdf', waits=load, url=url, path=path, max_time=max_time, archives=bool(archives), load=load)):
        return answer['ctype'], answer['name']
    got = got or ladder(url, lambda g: g if g.is_pdf() else None, archives, max_time, load=load)
    if not got:
        return '', ''
    with open(path, 'wb') as f:
        f.write(got.body)
    names = re.findall(r'\bfilename\*?=(?:[\w-]+\'[\w-]*\')?"?([^";\r\n]+)', got.headers.get('content-disposition', ''))
    base = unquote(urlparse(got.url).path.rsplit('/', 1)[-1])
    return 'application/pdf', unquote(names[-1]).strip() if names else base if base.lower().endswith('.pdf') else ''


def fetch_page(url, max_time=25):
    """(HTML, final URL) of the live page at url by the first step that isn't refused, or ('', url)."""
    if (program := compiled.program()) and (answer := compiled.call(program, 'page', url=url, max_time=max_time)):
        return answer['html'], answer['url']
    got = ladder(url, lambda g: g if not g.is_pdf() else None, archives=False, max_time=max_time)
    return (got.text(), got.url) if got else ('', url)


def fetch_for_method(url, method):
    """Fetch using one step of the ladder. Returns (d, used_method); d is {'pdf': True} when it
    gave a PDF. 'native', 'native-md' and 'native-page' are the browser step."""
    method = 'browser' if method.startswith('native') else method
    if method not in steps.STEPS:
        return {}, method
    d, used, _ = article.fetch_article(url, only={method})
    if not d and method in steps.ARCHIVE_NAMES:
        print({'wayback': 'No Wayback Machine snapshot found for this URL'
                          + ('' if INTERNET_ARCHIVE_API_KEY else ' (Save Page Now needs Internet Archive keys)') + '.',
               'common-crawl': 'Not in the newest Common Crawl crawls.',
               'archive-is': 'archive.is requires a captcha for this URL.\n'
                             'Please visit this URL, save the page, and solve the captcha:\n'
                             f'https://archive.is/?url={quote(url, safe=":/?")}',
               'arquivo': 'No Arquivo.pt snapshot found for this URL.'}[method], file=sys.stderr)
    return d, used or method


GOOGLEBOT_UA = 'Googlebot/2.1 (+http://www.google.com/bot.html)'

"""Pages saved from the browser (.html, .webarchive)."""

import html, os, plistlib, re, sys
from urllib.parse import quote, unquote, urljoin
from lib.web import article, checks, http, parse


_SAVED_PAGE = ('.html', '.htm', '.xhtml', '.webarchive')


def read_saved_page(path):
    """(HTML, address it was saved from or '') of a page the user saved: Safari's .webarchive (its
    main resource), else an HTML file with Chrome's 'saved from url' comment or the page's
    canonical or og:url tag."""
    if path.lower().endswith('.webarchive'):
        with open(path, 'rb') as f:
            main = plistlib.load(f).get('WebMainResource', {})
        try:
            page = main.get('WebResourceData', b'').decode(main.get('WebResourceTextEncodingName') or 'utf-8', errors='replace')
        except LookupError:
            page = main.get('WebResourceData', b'').decode('utf-8', errors='replace')
        return page, main.get('WebResourceURL', '')
    with open(path, 'rb') as f:
        got = http.Got(200, '', {}, f.read())
    page = got.text()
    m = re.search(r'<!-- saved from url=\(\d+\)(\S+?) ?-->', page[:2000]) or \
        re.search(r'<link\b[^>]*rel=["\']canonical["\'][^>]*href=["\']([^"\']+)', page, re.I) or \
        re.search(r'<link\b[^>]*href=["\']([^"\']+)["\'][^>]*rel=["\']canonical', page, re.I) or \
        re.search(r'<meta\b[^>]*property=["\']og:url["\'][^>]*content=["\']([^"\']+)', page, re.I)
    url = html.unescape(m.group(1)) if m else ''
    return page, url if url.startswith(('http://', 'https://')) and '//localhost' not in url else ''


def saved_page_files(path, page, base):
    """{url: bytes} of the files a saved page holds besides its HTML: a .webarchive's subresources,
    or the files of a page saved with them (Chrome's 'Webpage, Complete': <name>_files/), each
    under the URL the page's own links resolve to from base."""
    if path.lower().endswith('.webarchive'):
        with open(path, 'rb') as f:
            archive = plistlib.load(f)
        return {r['WebResourceURL']: r.get('WebResourceData', b'') for r in archive.get('WebSubresources', [])
                if r.get('WebResourceURL')}
    files, folder = {}, os.path.dirname(path)
    for refs in re.findall(r'(?:src|href|srcset)=["\']([^"\']+)["\']', page, re.I):
        for ref in (part.strip().split(' ')[0] for part in html.unescape(refs).split(',')):
            local = os.path.normpath(os.path.join(folder, unquote(ref.split('?')[0].split('#')[0])))
            if ref and not re.match(r'[a-z][\w+.-]*:', ref, re.I) and os.path.isfile(local):
                with open(local, 'rb') as f:
                    files[urljoin(base, ref)] = f.read()
    return files


def save_saved_page(path, args):
    """A page the user saved in their browser → docs/, as if read from its link (--source, else the
    address in the file), with the images it holds."""
    page, found = read_saved_page(path)
    url = args.source or found
    from lib import spotify
    if spotify.is_spotify_episode(url):
        return spotify.save_spotify_page(path, page, url, args)
    if not url:
        print('The saved page names no address: pass its link with --source <url>.', file=sys.stderr)
    base = url or 'file://' + quote(path)
    d = parse.parse_page(page, base)
    if not checks.usable(d):
        print(f'No usable text in {path}', file=sys.stderr)
        return
    article.save_web(url or path, args, d, 'saved', copies=saved_page_files(path, page, base))

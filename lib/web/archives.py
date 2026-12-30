"""Web archives: Wayback Machine, archive.is, Arquivo.pt, Common Crawl."""

import gzip, json, os, re, subprocess, sys, time
from urllib.parse import quote, urlencode, urljoin, urlparse
from lib.config import COMMON_CRAWL_INDEXES, INTERNET_ARCHIVE_API_KEY, MIN_WORDS, WAYBACK_SAVE_WAIT
from lib.web import checks, compiled, http, links, parse


def _with_archive(d, archive_url):
    """Remember which archived copy the content came from (second 'url' value); d itself for a
    live copy (no archive_url)."""
    return dict(d, archive_url=archive_url) if d and archive_url else d


def raw_snapshot(url):
    """A Wayback or Arquivo.pt snapshot address in its id_ form: the file as it was captured (a page
    without the archive's toolbar, or the PDF itself)."""
    return re.sub(r'(/\d{14})[a-z_]*/', r'\1id_/', url, count=1)


def wayback_snapshot(url):
    """Return the most recent Wayback Machine snapshot URL, or None."""
    try:
        api = f'https://archive.org/wayback/available?url={quote(url, safe="")}'
        data = http.get_json(api, max_time=10, follow=False) or {}
        snapshot = data.get('archived_snapshots', {}).get('closest', {})
        if snapshot.get('available'):
            return snapshot['url']
    except Exception:
        pass
    return None


def clean_archive_content(d, original_url):
    """Remove archive.is artifacts and restore original metadata."""
    content = d.get('content', '')
    # Remove leading archive.is header table
    content = re.sub(r'^<table>.*?</table>\s*', '', content, flags=re.DOTALL)
    # Strip archive.is URL prefix: https://archive.is/o/ID/https://... → https://...
    content = re.sub(r'https://archive\.is/o/[A-Za-z0-9]+/', '', content)
    # Remove archive.is scroll-position footer: [0%](url) [10%](url) ... [100%](url)
    content = re.sub(r'\n\[0%\].*', '', content, flags=re.DOTALL)
    d = dict(d)
    d['content'] = content.strip()
    # Restore site from original URL domain
    d['site'] = links.site_name(original_url)
    # Clear author/published — archive.is values are unreliable
    if 'archive' in (d.get('author') or '').lower():
        d['author'] = ''
    d['published'] = ''
    return d


def archive_is_snapshot(url):
    """Return the most recent archive.is snapshot URL if one exists, or None."""
    try:
        result = http.curl(f'https://archive.is/newest/{url}', '-I', max_time=10, text=True, follow=False)
        for line in result.stdout.split('\n'):
            if line.lower().startswith('location:'):
                loc = line.split(':', 1)[1].strip()
                # Matches both https://archive.is/AbCdE and https://archive.is/20260101120000/https://...
                if re.match(r'https://archive\.is/[A-Za-z0-9]', loc):
                    return loc
    except Exception:
        pass
    return None


def archive_is_save(url):
    """Submit URL to archive.is and return snapshot URL, or None."""
    try:
        result = http.curl('https://archive.is/submit/', '-D', '-', '-o', os.devnull, '-X', 'POST', '-d', f'url={quote(url, safe="")}&anyway=1', max_time=85, text=True, follow=False)
        for line in result.stdout.split('\n'):
            line = line.strip()
            if line.lower().startswith('location:'):
                loc = line.split(':', 1)[1].strip()
                if 'archive.is/' in loc:
                    return loc
            if line.lower().startswith('refresh:') and 'url=' in line.lower():
                return line.split('url=', 1)[1].strip()
    except Exception:
        pass
    return None


def wayback_save(url):
    """Ask the Wayback Machine for a fresh snapshot (Save Page Now) and return its URL, or None.
    Needs INTERNET_ARCHIVE_API_KEY. A snapshot from the last day is returned instead of a new capture."""
    if not INTERNET_ARCHIVE_API_KEY:
        return None
    # --location-trusted: curl drops the Authorization header on redirects otherwise
    auth = ('-H', f'Authorization: LOW {INTERNET_ARCHIVE_API_KEY}', '-H', 'Accept: application/json', '--location-trusted')
    print('Saving a fresh Wayback Machine snapshot...', file=sys.stderr, flush=True)
    try:
        r = http.get_json('https://web.archive.org/save', *auth, '--data-urlencode', f'url={url}',
                          '-d', 'if_not_archived_within=1d', max_time=60) or {}
        job, deadline = r.get('job_id'), time.time() + WAYBACK_SAVE_WAIT
        while job and time.time() < deadline:
            time.sleep(3)
            r = http.get_json(f'https://web.archive.org/save/status/{job}', *auth, max_time=20) or {}
            if r.get('status') == 'success':
                return f"https://web.archive.org/web/{r['timestamp']}/{r['original_url']}"
            if r.get('status') != 'pending':
                break
        print(f"Save Page Now failed: {r.get('message') or r.get('status_ext') or 'no snapshot in time'}",
              file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass
    return None


def common_crawl_page(url):
    """The newest copy of url in the last COMMON_CRAWL_INDEXES Common Crawl crawls, as (content
    type, bytes), or None. The index lists where the page sits in a crawl file; only that record
    is downloaded."""
    if COMMON_CRAWL_INDEXES <= 0:
        return None
    try:
        crawls = http.get_json('https://index.commoncrawl.org/collinfo.json') or []
        for crawl in crawls[:COMMON_CRAWL_INDEXES]:
            r = http.curl(crawl['cdx-api'], '-G', '--data-urlencode', f'url={url}', '-d', 'output=json',
                     '-d', 'filter==status:200', max_time=20, text=True)
            hits = [h for h in (json.loads(x) for x in r.stdout.splitlines() if x.startswith('{')) if 'offset' in h]
            if not hits:
                continue                                  # not in this crawl (or the index is busy)
            hit = hits[-1]
            start = int(hit['offset'])
            raw = http.curl('https://data.commoncrawl.org/' + hit['filename'], '-r',
                       f"{start}-{start + int(hit['length']) - 1}", max_time=30).stdout
            _, head, body = gzip.decompress(raw).split(b'\r\n\r\n', 2)   # WARC header, HTTP header, page
            ctype = re.search(rb'(?im)^content-type:\s*([^\r\n]+)', head)
            return (ctype.group(1).decode('latin-1') if ctype else ''), body
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, EOFError):
        pass
    return None


def arquivo_snapshot(url):
    """The newest Arquivo.pt snapshot URL of url, or None."""
    try:
        r = http.curl('https://arquivo.pt/textsearch', '-G', '--data-urlencode', f'versionHistory={url}',
                 '-d', 'maxItems=1', max_time=20, text=True)
        items = json.loads(r.stdout).get('response_items') or []
        if items:
            return f"https://arquivo.pt/wayback/{items[0]['tstamp']}/{items[0].get('originalURL') or url}"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass
    return None
WAYBACK_TRIES = 4        # tries per Wayback request when it is offline or returns nothing
WAYBACK_RETRY_WAIT = 15  # seconds between those tries


def wayback_get(url, max_time=60):
    """Body of a Wayback Machine URL as bytes (gzip undone), retried while the archive is
    'Temporarily Offline' or answers with nothing. None if it stays down."""
    for attempt in range(WAYBACK_TRIES):
        if attempt:
            print(f'Wayback Machine not answering, trying again in {WAYBACK_RETRY_WAIT} s '
                  f'({attempt + 1}/{WAYBACK_TRIES})...', file=sys.stderr, flush=True)
            time.sleep(WAYBACK_RETRY_WAIT)
        try:
            body = http.curl(url, max_time=max_time).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if body[:2] == b'\x1f\x8b':                     # stored still compressed
            try:
                body = gzip.decompress(body)
            except (OSError, EOFError):
                continue
        if why := checks.block_page(body):
            print(f'{why[0].upper()}{why[1:]}: {url}', file=sys.stderr)
            return None
        if body.strip() and not re.search(rb'<title>[^<]*Temporarily Offline', body[:5000], re.I):
            return body
    print(f'The Wayback Machine stayed unavailable for {url}', file=sys.stderr)
    return None


def wayback_cdx(url, *params, max_time=60):
    """Rows of a CDX query (timestamp, original, ...) as lists, without the header row."""
    query = urlencode([('url', url), ('output', 'json'), ('filter', 'statuscode:200')]
                      + [tuple(p.split('=', 1)) for p in params])
    body = wayback_get(f'https://web.archive.org/cdx/search/cdx?{query}', max_time=max_time)
    try:
        return json.loads(body)[1:] if body else []
    except ValueError:
        return []


def wayback_closest(url, ts, *params):
    """(timestamp, original) of the capture of url closest to ts, or None. Each archived file has
    its own capture time; asking for it under another page's timestamp returns nothing."""
    rows = wayback_cdx(url, 'fl=timestamp,original', f'closest={ts}', 'sort=closest', 'limit=1', *params)
    return tuple(rows[0][:2]) if rows else None


def _json_text(data):
    """(title, text, dates) from a CMS-style JSON reply: string fields with prose or HTML become
    markdown, fields named like createdAt/updated_at/publishedDate are kept as dates."""
    title, parts, dates = '', [], {}
    def walk(v, key=''):
        nonlocal title
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str):
            low = key.lower()
            if re.fullmatch(r'(created|updated|modified|published)(_?at|_?date|_?on)?', low):
                dates.setdefault(re.sub(r'[_]?(at|date|on)$', '', low), v)
            elif low in ('title', 'name', 'heading') and not title and len(v) < 200:
                title = v
            elif len(v) > 40 and (' ' in v or '<' in v) and not re.match(r'https?://\S+$', v):
                parts.append(parse.html_to_markdown(v) if re.search(r'<[a-z][^>]*>', v, re.I) else v)
    walk(data)
    return title, '\n\n'.join(dict.fromkeys(p.strip() for p in parts if p.strip())), dates


def wayback_js_page(original, ts, page_html):
    """Text of a JavaScript-rendered page from the archive: the page's own scripts (each at its
    own capture time) name the content API's host; a capture of that API whose URL holds the
    page's path is read as JSON. A parsed page dict, or {}."""
    slug = urlparse(original).path.strip('/').split('/')[-1]
    if not slug:
        return {}
    site = links.domain(urlparse(original).netloc)
    html_str = page_html.decode('utf-8', errors='replace')
    scripts = [urljoin(original, s) for s in re.findall(r'<script[^>]+src=["\']([^"\']+)', html_str, re.I)]
    scripts = [re.sub(r'^https?://web\.archive\.org/web/\d+[a-z_]*/', '', s) for s in scripts]
    scripts = [s for s in dict.fromkeys(scripts) if links.domain(urlparse(s).netloc) == site][:6]
    hosts = {urlparse(original).netloc}
    for script in scripts:
        hit = wayback_closest(script, ts)
        body = hit and wayback_get(f'https://web.archive.org/web/{hit[0]}id_/{hit[1]}')
        if body:
            hosts |= {h for h in re.findall(r'https?://([a-z0-9.-]+\.[a-z]{2,})', body.decode('utf-8', 'replace'), re.I)
                      if links.domain(h) == site}
    print(f'JavaScript page: looking for archived content from {", ".join(sorted(hosts))}', file=sys.stderr)
    found = []
    for host in sorted(hosts):
        found += [r for r in wayback_cdx(f'{host}/', 'matchType=prefix', 'fl=timestamp,original,mimetype',
                                         f'filter=original:.*[/=]{re.escape(slug)}([/?&#].*)?$', 'collapse=digest',
                                         'limit=200', max_time=90)
                  if r[1].rstrip('/') != original.rstrip('/') and 'html' not in r[2]]
    for stamp, api_url, _ in sorted(found, key=lambda r: abs(int(r[0][:14].ljust(14, '0')) - int(ts.ljust(14, '0')))):
        body = wayback_get(f'https://web.archive.org/web/{stamp}id_/{api_url}')
        try:
            title, text, dates = _json_text(json.loads(body)) if body else ('', '', {})
        except ValueError:
            continue
        if len(text.split()) > MIN_WORDS:
            when = f'{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}'
            note = (f'> [!note] Archived content API\n> The archived page is a JavaScript shell; this text is '
                    f'from [{api_url}](https://web.archive.org/web/{stamp}/{api_url}), captured {when}.')
            return parse.page_dict(f'{note}\n\n{text}', original, title, wordCount=len(text.split()),
                                   published=dates.get('published') or dates.get('created', ''),
                                   updated=dates.get('updated') or dates.get('modified', ''))
    return {}


def fetch_archived(url, kind, stamp, original):
    """An archive copy given as the link: read from that archive only, never archived again.
    Wayback: the capture closest to the link's date (a short date like 20201031 is fine), read
    raw; a JavaScript shell falls back to wayback_js_page. Returns (d, method)."""
    if (program := compiled.program()) and (answer := compiled.call(
            program, 'archived', url=url, kind=kind, stamp=stamp, original=original)):
        return answer['page'], kind
    if kind in ('archive-is', 'arquivo'):
        got = http.curl_get(raw_snapshot(url) if kind == 'arquivo' else url)
        if not got or checks.blocked(got):
            return {}, kind
        return _with_archive(parse.parse_page(got.text(), url, original or url), url), kind
    hit = wayback_closest(original, stamp)
    if not hit:
        print(f'No Wayback capture of {original} found.', file=sys.stderr)
        return {}, kind
    ts, archived = hit
    if ts[:len(stamp)] != stamp:
        print(f'Closest capture: {ts[:4]}-{ts[4:6]}-{ts[6:8]}', file=sys.stderr)
    snapshot = f'https://web.archive.org/web/{ts}/{archived}'
    body = wayback_get(f'https://web.archive.org/web/{ts}id_/{archived}')
    if not body:
        return {}, kind
    d = parse.parse_page(body.decode('utf-8', errors='replace'), snapshot, original)
    if not checks.usable(d):
        d = wayback_js_page(original, ts, body) or d
    return _with_archive(d, snapshot), kind

"""Fetching: curl and the Got answers every step returns."""

import os, re, subprocess, tempfile
from lib.config import CRAWLER_AGENT


def curl(url, *options, max_time=15, text=False, follow=True, capture=True):
    """Run curl -s on url (following redirects unless follow=False) with extra curl options,
    stopped after max_time seconds. Returns the CompletedProcess: stdout as bytes, or str with text=True.
    --compressed decodes a gzip/deflate body (Wayback's id_ snapshots are served with
    Content-Encoding: gzip) and only asks for encodings this curl can decode. Without a user agent
    in options it says it's defuddle: the Wayback Machine answers curl's own (curl/8.x) with a 429."""
    if '-A' not in options and not any(re.match(r'user-agent:', o, re.I) for o in options):
        options = ('-A', CRAWLER_AGENT, *options)
    return subprocess.run(['curl', '-sL' if follow else '-s', '--compressed', '--max-time', str(max_time), *options, url],
                          capture_output=capture, text=text, timeout=max_time + 5)


def _got(status, url, headers, body, archive_url=None):
    return {'status': status, 'url': url, 'headers': headers or {}, 'body': body or b'', 'via': '',
            'archive_url': archive_url}


def curl_get(url, headers=None, max_time=25):
    """url fetched by plain curl with these request headers, as a Got, or None."""
    with tempfile.TemporaryDirectory() as tmp:
        head, body = os.path.join(tmp, 'head'), os.path.join(tmp, 'body')
        try:
            out = curl(url, '-D', head, '-o', body, '-w', '%{http_code} %{url_effective}',
                       *[a for k, v in (headers or {}).items() for a in ('-H', f'{k}: {v}')],
                       max_time=max_time, text=True).stdout
            with open(head, encoding='latin-1') as f:
                block = re.split(r'\r?\n\r?\n(?=HTTP/)', f.read().strip())[-1]   # the last redirect's
            with open(body, 'rb') as f:
                data = f.read()
        except (OSError, subprocess.SubprocessError):
            return None
    status, _, final = out.partition(' ')
    fields = (line.partition(':') for line in block.splitlines()[1:])
    return _got(int(status) if status.isdigit() else 0, final or url,
                {k.strip().lower(): v.strip() for k, _, v in fields if v}, data)


def is_pdf(got):
    return b'%PDF-' in got['body'][:1024]


def got_text(got):
    """A Got's body as text, in the charset its headers or the page name (UTF-8 otherwise)."""
    m = re.search(r'charset=["\']?([\w-]+)', got['headers'].get('content-type', '')) or \
        re.search(r'charset=["\']?([\w-]+)', got['body'][:2000].decode('ascii', errors='replace'))
    try:
        return got['body'].decode(m.group(1) if m else 'utf-8', errors='replace')
    except LookupError:
        return got['body'].decode('utf-8', errors='replace')

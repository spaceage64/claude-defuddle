"""Fetching: curl, and the Got answer every step returns."""

import json, os, re, subprocess, tempfile
from dataclasses import dataclass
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


@dataclass
class Got:
    """One answer to a request, from any step: live, Safari's cache or an archive."""
    status: int
    url: str                   # after redirects
    headers: dict              # lower-case names
    body: bytes
    archive_url: str = None    # the snapshot, for an archived copy
    via: str = ''              # the ladder step that got it
    get: object = None         # that step's fetch (md_source asks it for the page's .md)

    def __post_init__(self):
        self.headers, self.body = self.headers or {}, self.body or b''

    def is_pdf(self):
        return b'%PDF-' in self.body[:1024]

    def text(self):
        """The body as text, in the charset the headers or the page name (UTF-8 otherwise)."""
        m = re.search(r'charset=["\']?([\w-]+)', self.headers.get('content-type', '')) or \
            re.search(r'charset=["\']?([\w-]+)', self.body[:2000].decode('ascii', errors='replace'))
        try:
            return self.body.decode(m.group(1) if m else 'utf-8', errors='replace')
        except LookupError:
            return self.body.decode('utf-8', errors='replace')


def get_json(url, *options, max_time=15, follow=True):
    """The JSON an API answers url with (curl, with these extra options), or None."""
    try:
        return json.loads(curl(url, *options, max_time=max_time, follow=follow).stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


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
    return Got(int(status) if status.isdigit() else 0, final or url,
                {k.strip().lower(): v.strip() for k, _, v in fields if v}, data)

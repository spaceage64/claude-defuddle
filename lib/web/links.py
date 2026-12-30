"""Links: tracking parameters, archive links."""

import re
from urllib.parse import urlparse, urlunparse


_TRACKING_PARAM = re.compile(r'utm_\w+|fbclid|gclid|dclid|gbraid|wbraid|msclkid|yclid|twclid|igshid|'
                             r'mc_cid|mc_eid|_hsenc|_hsmi|mkt_tok|ref_src|ref_url|share_source|si', re.I)


def clean_url(url):
    """Strip the fragment and tracking parameters (utm_*, fbclid, ...) from a URL. Other query
    parameters stay: many pages are chosen by one (e.g. trader.aspx?id=symboldirdefs)."""
    p = urlparse(url)
    query = '&'.join(kv for kv in p.query.split('&') if kv and not _TRACKING_PARAM.fullmatch(kv.split('=', 1)[0]))
    return urlunparse((p.scheme, p.netloc, p.path, p.params, query, ''))


ARCHIVE_TODAY = r'archive\.(?:is|ph|today|li|vn|md|fo)'   # archive.today's domains
_ARCHIVE_HOST = re.compile(r'https?://(?:web\.archive\.org|arquivo\.pt|' + ARCHIVE_TODAY + ')/')
# Snapshot URL prefix before the original URL (Wayback Machine, Arquivo.pt)
_ARCHIVE_PREFIX = re.compile(r'https?://(?:web\.archive\.org/web|arquivo\.pt/(?:wayback|noFrame/replay))/\d+(?:[a-z]{2}_)?/')


# ─── Archived copies given as the link ────────────────────────────────────────

_ARCHIVED = [
    ('wayback',    re.compile(r'https?://web\.archive\.org/web/(\d{1,14})(?:[a-z]{2}_)?/(.+)')),
    ('archive-is', re.compile(r'https?://' + ARCHIVE_TODAY + r'/(\d{8,14}|\d{4}\.\d\d\.\d\d-\d{6}|newest|oldest)/(.+)')),
    ('archive-is', re.compile(r'https?://' + ARCHIVE_TODAY + r'/([A-Za-z0-9]{4,6})()$')),
    ('arquivo',    re.compile(r'https?://arquivo\.pt/(?:wayback|noFrame/replay)/(\d{1,14})(?:[a-z]{2}_)?/(.+)')),
]


def archived_link(url):
    """(archive, timestamp or id, original URL) when url is a copy in a web archive, else None.
    The original is '' for archive.today's short links (archive.ph/AbCdE)."""
    for name, pattern in _ARCHIVED:
        m = pattern.match(url)
        if m:
            return name, m.group(1), re.sub(r'^(https?):/+', r'\1://', m.group(2))
    return None


def host(url):
    """url's host as sites are compared by: lower case, without port and www."""
    return urlparse(url).netloc.lower().split(':')[0].removeprefix('www.')


def site_name(url):
    """url's site as a note names it (the 'site' field): its host without www."""
    return re.sub(r'^www\.', '', urlparse(url).netloc)


_SECOND_LEVEL = ('co', 'com', 'org', 'net', 'ac', 'gov', 'edu')   # bbc.co.uk, abc.net.au


def domain(host):
    """The domain a host belongs to: wikipedia.org for en.wikipedia.org, bbc.co.uk for www.bbc.co.uk."""
    parts = host.lower().split(':')[0].split('.')
    return '.'.join(parts[-3 if len(parts) > 2 and parts[-2] in _SECOND_LEVEL else -2:])

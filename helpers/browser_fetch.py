"""
browser_fetch.py — fetch a link looking like a browser: curl_cffi's profile of that browser (its TLS
and HTTP/2 fingerprint) and the headers it sends. Run by defuddle with uv:

    uv run --no-project --with curl_cffi python browser_fetch.py \
        URL NAME FAMILY VERSION SYSTEM LANGUAGE EXTRA_HEADERS_JSON OUT_FILE TIMEOUT

NAME: safari, chrome, edge, brave, chromium or firefox; FAMILY: its profile family (safari,
chrome, firefox); VERSION: the installed version ('' = the newest profile); SYSTEM: the user
agent's platform part ('Macintosh; Intel Mac OS X 10_15_7'); LANGUAGE: Accept-Language ('' =
none). The body goes to OUT_FILE; stdout is one JSON line: {"status", "url" (after redirects),
"profile", "headers" (lower-case names)}, or {"error", "profile"}.
"""
import json, re, sys
from curl_cffi import requests, BrowserType
url, name, family, installed, system, lang, extra, out, timeout = sys.argv[1:7] + [json.loads(sys.argv[7]), sys.argv[8], int(sys.argv[9])]
macos = system.startswith('Macintosh')
def version(d):   # safari270 = 27.0, safari2601 = 26.0.1, chrome154 = 154
    return (int(d[:2]),) + tuple(int(x) for x in (d[2:3], d[3:]) if x) if family == 'safari' else (int(d),)


def _sec_ch_ua(major, brand):
    """sec-ch-ua as Chromium builds it for this major version: its brand, Chromium and a GREASE
    brand whose characters, version and order follow from the major version."""
    chars, versions = ' (:-./);=?_', ['8', '99', '24']
    grease = (f'Not{chars[major % 11]}A{chars[(major + 1) % 11]}Brand', versions[major % 3])
    brands = [grease, ('Chromium', str(major))] + ([(brand, str(major))] if brand else [])
    orders = [[0, 1, 2], [0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0]] if brand else [[0, 1], [1, 0]]
    order, out = orders[major % len(orders)], [None] * len(brands)
    for i, b in enumerate(brands):
        out[order[i]] = b
    return ', '.join(f'"{b}";v="{v}"' for b, v in out)


def browser_headers(name, family, version, system, lang):
    """User agent, client hints and Accept-Language of this browser and version on this system
    (system: the user agent's platform part)."""
    major = int(version.split('.')[0])
    headers = {'Accept-Language': lang} if lang else {}
    if family == 'safari':
        headers['User-Agent'] = (f'Mozilla/5.0 ({system}) AppleWebKit/605.1.15 (KHTML, like Gecko) '
                                 f'Version/{version} Safari/605.1.15')
    elif family == 'firefox':
        headers['User-Agent'] = f'Mozilla/5.0 ({system.replace("10_15_7", "10.15")}; rv:{major}.0) Gecko/20100101 Firefox/{major}.0'
    else:
        headers['User-Agent'] = (f'Mozilla/5.0 ({system}) AppleWebKit/537.36 (KHTML, like Gecko) '
                                 f'Chrome/{major}.0.0.0 Safari/537.36' + (f' Edg/{major}.0.0.0' if name == 'edge' else ''))
        brand = {'edge': 'Microsoft Edge', 'brave': 'Brave', 'chromium': None}.get(name, 'Google Chrome')
        platform = 'macOS' if system.startswith('Mac') else 'Windows' if system.startswith('Win') else 'Linux'
        headers.update({'sec-ch-ua': _sec_ch_ua(major, brand), 'sec-ch-ua-platform': f'"{platform}"'})
    return headers


profiles = {}
for b in BrowserType:
    m = re.fullmatch(family + r'(\d{2,})(_macos)?', b.value)
    if m and (version(m.group(1)) not in profiles or bool(m.group(2)) == macos):
        profiles[version(m.group(1))] = b.value
want = tuple(int(x) for x in re.findall(r'\d+', installed)) or max(profiles)
profile = profiles[max([v for v in profiles if v <= want] or profiles)]
headers = {**browser_headers(name, family, installed or '.'.join(map(str, max([v for v in profiles if v <= want] or profiles))),
                             system, lang), **extra}
headers['Sec-Fetch-Site'] = 'cross-site' if 'Referer' in headers else 'none'
try:
    r = requests.get(url, impersonate=profile, headers=headers, timeout=timeout)
    with open(out, 'wb') as f:
        f.write(r.content)
    print(json.dumps({'status': r.status_code, 'url': r.url, 'profile': profile,
                      'headers': {k.lower(): v for k, v in r.headers.items()}}))
except Exception as e:
    print(json.dumps({'error': str(e), 'profile': profile}))

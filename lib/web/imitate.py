"""Fetching like the user's browser (curl_cffi through uv)."""

import functools, inspect, json, os, plistlib, re, shutil, subprocess, sys, tempfile, time
from lib.config import BROWSER
from lib.web import http


# ─── Browser fetch and bpc site rules ─────────────────────────────────────────

# A fetch that looks like the browser used here (BROWSER): curl_cffi's newest profile of that browser
# up to its installed version gives the TLS (JA3/JA4) and HTTP/2 fingerprint; the user agent, client
# hints and language are set to that browser, version and system. curl_cffi is updated every
# BROWSER_UPDATE_DAYS, so profiles for new browser versions arrive.
BROWSER_UPDATE_DAYS = 7
BROWSER_CHECKED = '~/.cache/defuddle/curl_cffi-updated'
_BROWSER_FETCH = r'''
import json, re, sys
from curl_cffi import requests, BrowserType
url, name, family, installed, system, lang, extra, out, timeout = sys.argv[1:7] + [json.loads(sys.argv[7]), sys.argv[8], int(sys.argv[9])]
macos = system.startswith('Macintosh')
def version(d):   # safari270 = 27.0, safari2601 = 26.0.1, chrome154 = 154
    return (int(d[:2]),) + tuple(int(x) for x in (d[2:3], d[3:]) if x) if family == 'safari' else (int(d),)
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
'''

# Browsers by app id (macOS), ProgId (Windows) or .desktop name (Linux): (name, profile family).
# Chromium browsers share Chrome's TLS; they differ in the brand they send in sec-ch-ua.
_BROWSERS = [(r'safari', ('safari', 'safari')), (r'edge|msedge', ('edge', 'chrome')),
             (r'brave', ('brave', 'chrome')), (r'firefox|librewolf|waterfox|zen', ('firefox', 'firefox')),
             (r'chromium', ('chromium', 'chrome')), (r'chrome|vivaldi|arc|thebrowser|opera', ('chrome', 'chrome'))]


def _run(*cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return ''


def _default_browser():
    """(name, installed version) of the default web browser, or ('', '')."""
    if sys.platform == 'darwin':
        plist = os.path.expanduser('~/Library/Preferences/com.apple.LaunchServices/'
                                   'com.apple.launchservices.secure.plist')
        try:
            with open(plist, 'rb') as f:
                handlers = plistlib.load(f).get('LSHandlers', [])
            app = next((h.get('LSHandlerRoleAll', '') for h in handlers if h.get('LSHandlerURLScheme') == 'https'),
                       'com.apple.safari')
        except (OSError, plistlib.InvalidFileException, ValueError):
            app = 'com.apple.safari'
        name = next((n for p, (n, _) in _BROWSERS if re.search(p, app, re.I)), '')
        path = next(iter(_run('mdfind', f'kMDItemCFBundleIdentifier == "{app}"').split('\n')), '')
        if app.lower() == 'com.apple.safari' or not path:
            path = path or '/Applications/Safari.app'
        try:
            with open(os.path.join(path, 'Contents/Info.plist'), 'rb') as f:
                return name, plistlib.load(f).get('CFBundleShortVersionString', '')
        except (OSError, plistlib.InvalidFileException, ValueError):
            return name, ''
    if sys.platform == 'win32':
        key = r'HKCU\Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice'
        prog = (re.search(r'ProgId\s+REG_SZ\s+(\S+)', _run('reg', 'query', key)) or [None, ''])[1]
        name = next((n for p, (n, _) in _BROWSERS if re.search(p, prog, re.I)), '')
        beacon = {'chrome': r'HKCU\Software\Google\Chrome\BLBeacon', 'edge': r'HKCU\Software\Microsoft\Edge\BLBeacon',
                  'brave': r'HKCU\Software\BraveSoftware\Brave-Browser\BLBeacon',
                  'firefox': r'HKLM\SOFTWARE\Mozilla\Mozilla Firefox'}.get(name)
        out = _run('reg', 'query', beacon) if beacon else ''
        m = re.search(r'(?:version|CurrentVersion)\s+REG_SZ\s+([\d.]+)', out)
        return name, m.group(1) if m else ''
    desktop = _run('xdg-settings', 'get', 'default-web-browser').strip()
    name = next((n for p, (n, _) in _BROWSERS if re.search(p, desktop, re.I)), '')
    command = {'chrome': 'google-chrome', 'chromium': 'chromium', 'edge': 'microsoft-edge',
               'brave': 'brave-browser', 'firefox': 'firefox'}.get(name)
    m = re.search(r'(\d+(?:\.\d+)+)', _run(command, '--version')) if command and shutil.which(command) else None
    return name, m.group(1) if m else ''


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


def _language():
    """Accept-Language from the system's first language, as browsers send it: en-GB,en;q=0.9."""
    if sys.platform == 'darwin':
        m = re.search(r'"?([A-Za-z]{2,3}(?:-[A-Za-z0-9]+)*)"?\s*[,)]', _run('defaults', 'read', '-g', 'AppleLanguages'))
        lang = m.group(1) if m else ''
    else:
        import locale
        lang = (locale.getlocale()[0] or os.environ.get('LANG', '')).split('.')[0].replace('_', '-')
    return f'{lang},{lang.split("-")[0]};q=0.9' if '-' in lang else lang


def browser_headers(name, family, version, system, lang):
    """User agent, client hints and Accept-Language of this browser and version on this system
    (system: the user agent's platform part). Runs inside the fetch script too."""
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


@functools.cache
def _browser():
    """(name, profile family, installed version) of the browser to look like: BROWSER, or the
    default browser with 'auto' (Chrome when it can't be found). Without a version, the fetch
    uses the newest profile and its version."""
    name, installed = _default_browser() if BROWSER == 'auto' else (BROWSER, '')
    family = dict(v for _, v in _BROWSERS).get(name)
    return (name, family, installed) if family else ('chrome', 'chrome', '')


_browser_warned = []


def browser_fetch(url, extra=None, browser=None, max_time=25):
    """url fetched like the browser used here (or browser: (name, family, version), e.g. CHROME):
    its TLS and HTTP/2 fingerprint (curl_cffi, through uv) and its headers, plus extra headers.
    A Got, or None without uv or on failure."""
    if not shutil.which('uv'):
        return None
    name, family, installed = browser or _browser()
    system = {'darwin': 'Macintosh; Intel Mac OS X 10_15_7', 'win32': 'Windows NT 10.0; Win64; x64'
              }.get(sys.platform, 'X11; Linux x86_64')
    script = '\n'.join([_BROWSER_FETCH.split('\nprofiles = {}')[0], inspect.getsource(_sec_ch_ua),
                        inspect.getsource(browser_headers), 'profiles = {}' + _BROWSER_FETCH.split('\nprofiles = {}')[1]])
    checked = os.path.expanduser(BROWSER_CHECKED)
    try:
        upgrade = time.time() - os.path.getmtime(checked) > BROWSER_UPDATE_DAYS * 86400
    except OSError:
        upgrade = True
    fd, out = tempfile.mkstemp(prefix='defuddle-')
    os.close(fd)
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'curl_cffi',
                            *(['--upgrade-package', 'curl_cffi'] if upgrade else []), 'python', '-c',
                            script, url, name, family, installed, system, _language(), json.dumps(extra or {}),
                            out, str(max_time)],
                           capture_output=True, text=True, timeout=max_time + (95 if upgrade else 35))
        answer = json.loads(r.stdout)
        with open(out, 'rb') as f:
            body = f.read()
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    finally:
        os.remove(out)
    if upgrade:
        os.makedirs(os.path.dirname(checked), exist_ok=True)
        open(checked, 'w').close()
    major = installed.split('.')[0]
    if major and not re.match(family + major + ('' if family == 'safari' else r'(?!\d)'), answer['profile']) \
            and not _browser_warned:
        _browser_warned.append(1)
        print(f'Note: curl_cffi has no {family} {major} profile yet; using {answer["profile"]}.', file=sys.stderr)
    return None if 'error' in answer else http.Got(answer['status'], answer['url'], answer['headers'], body)

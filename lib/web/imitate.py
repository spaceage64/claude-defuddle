"""Fetching like the user's browser (curl_cffi through uv)."""

import functools, json, os, plistlib, re, shutil, subprocess, sys, tempfile, time
from lib.config import BROWSER
from lib import programs
from lib.web import http


# ─── Browser fetch ────────────────────────────────────────────────────────────

# A fetch that looks like the browser used here (BROWSER): curl_cffi's newest profile of that browser
# up to its installed version gives the TLS (JA3/JA4) and HTTP/2 fingerprint; the user agent, client
# hints and language are set to that browser, version and system. curl_cffi is updated every
# BROWSER_UPDATE_DAYS, so profiles for new browser versions arrive.
BROWSER_UPDATE_DAYS = 7
BROWSER_CHECKED = '~/.cache/defuddle/curl_cffi-updated'
# The fetch itself: helpers/browser_fetch.py, run with uv (curl_cffi).

# Browsers by app id (macOS), ProgId (Windows) or .desktop name (Linux): (name, profile family).
# Chromium browsers share Chrome's TLS; they differ in the brand they send in sec-ch-ua.
_BROWSERS = [(r'safari', ('safari', 'safari')), (r'edge|msedge', ('edge', 'chrome')),
             (r'brave', ('brave', 'chrome')), (r'firefox|librewolf|waterfox|zen', ('firefox', 'firefox')),
             (r'chromium', ('chromium', 'chrome')), (r'chrome|vivaldi|arc|thebrowser|opera', ('chrome', 'chrome'))]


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
        path = next(iter(programs.run('mdfind', f'kMDItemCFBundleIdentifier == "{app}"').split('\n')), '')
        if app.lower() == 'com.apple.safari' or not path:
            path = path or '/Applications/Safari.app'
        try:
            with open(os.path.join(path, 'Contents/Info.plist'), 'rb') as f:
                return name, plistlib.load(f).get('CFBundleShortVersionString', '')
        except (OSError, plistlib.InvalidFileException, ValueError):
            return name, ''
    if sys.platform == 'win32':
        key = r'HKCU\Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice'
        prog = (re.search(r'ProgId\s+REG_SZ\s+(\S+)', programs.run('reg', 'query', key)) or [None, ''])[1]
        name = next((n for p, (n, _) in _BROWSERS if re.search(p, prog, re.I)), '')
        beacon = {'chrome': r'HKCU\Software\Google\Chrome\BLBeacon', 'edge': r'HKCU\Software\Microsoft\Edge\BLBeacon',
                  'brave': r'HKCU\Software\BraveSoftware\Brave-Browser\BLBeacon',
                  'firefox': r'HKLM\SOFTWARE\Mozilla\Mozilla Firefox'}.get(name)
        out = programs.run('reg', 'query', beacon) if beacon else ''
        m = re.search(r'(?:version|CurrentVersion)\s+REG_SZ\s+([\d.]+)', out)
        return name, m.group(1) if m else ''
    desktop = programs.run('xdg-settings', 'get', 'default-web-browser').strip()
    name = next((n for p, (n, _) in _BROWSERS if re.search(p, desktop, re.I)), '')
    command = {'chrome': 'google-chrome', 'chromium': 'chromium', 'edge': 'microsoft-edge',
               'brave': 'brave-browser', 'firefox': 'firefox'}.get(name)
    m = re.search(r'(\d+(?:\.\d+)+)', programs.run(command, '--version')) if command and shutil.which(command) else None
    return name, m.group(1) if m else ''


def _language():
    """Accept-Language from the system's first language, as browsers send it: en-GB,en;q=0.9."""
    if sys.platform == 'darwin':
        m = re.search(r'"?([A-Za-z]{2,3}(?:-[A-Za-z0-9]+)*)"?\s*[,)]', programs.run('defaults', 'read', '-g', 'AppleLanguages'))
        lang = m.group(1) if m else ''
    else:
        import locale
        lang = (locale.getlocale()[0] or os.environ.get('LANG', '')).split('.')[0].replace('_', '-')
    return f'{lang},{lang.split("-")[0]};q=0.9' if '-' in lang else lang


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
    checked = os.path.expanduser(BROWSER_CHECKED)
    try:
        upgrade = time.time() - os.path.getmtime(checked) > BROWSER_UPDATE_DAYS * 86400
    except OSError:
        upgrade = True
    fd, out = tempfile.mkstemp(prefix='defuddle-')
    os.close(fd)
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'curl_cffi',
                            *(['--upgrade-package', 'curl_cffi'] if upgrade else []), 'python',
                            programs.helper('browser_fetch.py'), url, name, family, installed, system, _language(), json.dumps(extra or {}),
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

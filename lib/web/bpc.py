"""Bypass Paywalls Clean's site rules: user agent, referrer, headers."""

import functools, json, os, random, re, sys, tempfile, time, zipfile
from urllib.parse import urlparse
from lib.config import BPC_SOURCE_URL, BPC_UPDATE_DAYS
from lib.web import http


BPC_CACHE = '~/.cache/defuddle/bpc-sites.json'
_BPC_FIELDS = ('useragent', 'useragent_custom', 'headers_custom', 'referer', 'referer_custom', 'random_ip')


def _js_value(src, i=0):
    """(value, end) of the JavaScript literal at src[i]: objects, arrays, strings, numbers,
    true/false/null and regex literals (as their source text). Reads the rules file as data;
    nothing in it is run."""
    def skip(i):
        while True:
            m = re.compile(r'\s+|//[^\n]*|/\*.*?\*/', re.S).match(src, i)
            if not m or m.end() == i:
                return i
            i = m.end()
    i = skip(i)
    c = src[i]
    if c in '{[':
        close, out = ('}', {}) if c == '{' else (']', [])
        i = skip(i + 1)
        while src[i] != close:
            if c == '{':
                m = re.compile(r'"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\'|([\w$]+)').match(src, i)
                key = _js_unescape(m.group(1) if m.group(1) is not None else m.group(2)) \
                      if m.group(3) is None else m.group(3)
                i = skip(m.end())
                assert src[i] == ':', f'expected : at {i}'
                out[key], i = _js_value(src, i + 1)
            else:
                value, i = _js_value(src, i)
                out.append(value)
            i = skip(i)
            if src[i] == ',':
                i = skip(i + 1)
        return out, i + 1
    if c in '"\'':
        m = re.compile(c + r'((?:[^' + c + r'\\]|\\.)*)' + c, re.S).match(src, i)
        return _js_unescape(m.group(1)), m.end()
    if c == '/':
        m = re.compile(r'/((?:[^/\\\[\n]|\\.|\[(?:[^\]\\]|\\.)*\])+)/[a-z]*').match(src, i)
        return m.group(1), m.end()
    m = re.compile(r'-?\d+(?:\.\d+)?|[\w$.]+').match(src, i)
    word = m.group(0)
    value = {'true': True, 'false': False, 'null': None}.get(word, word)
    if re.fullmatch(r'-?\d+(?:\.\d+)?', word):
        value = float(word) if '.' in word else int(word)
    return value, m.end()


def _js_unescape(s):
    simple = {'n': '\n', 't': '\t', 'r': '\r', 'b': '\b', 'f': '\f', 'v': '\v', '0': '\0'}
    return re.sub(r'\\(u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|.)',
                  lambda m: chr(int(m.group(1).strip('u{}x'), 16)) if len(m.group(1)) > 1
                  else simple.get(m.group(1), m.group(1)), s, flags=re.S)


def _bpc_download():
    """The site rules from BPC_SOURCE_URL (a zip with sites.js) as {domain: rule}, or None.
    A rule keeps only what a fetch can use: the header fields and whether the site is read
    from archive.is. A group's exception replaces the rule for its domains."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'rules.zip')
        if http.curl(BPC_SOURCE_URL, '-o', path, max_time=120).returncode or not os.path.exists(path):
            return None
        try:
            with zipfile.ZipFile(path) as z:
                name = min((n for n in z.namelist() if n.endswith('/sites.js') or n == 'sites.js'), key=len)
                src = z.read(name).decode('utf-8', errors='replace')
            start = src.index('{', src.index('defaultSites'))
            sites, _ = _js_value(src, start)
        except (zipfile.BadZipFile, ValueError, KeyError, IndexError, AttributeError, AssertionError):
            return None
    out = {}
    def add(domains, rule, archive):
        fields = {k: rule[k] for k in _BPC_FIELDS if rule.get(k)}
        for domain in domains:
            if isinstance(domain, str) and not domain.startswith('#'):
                out[domain] = {**fields, **({'archive_is': True} if archive else {})}
    for title, rule in sites.items():
        if not isinstance(rule, dict):
            continue
        archive = 'fetch from archive.is' in title
        add(rule.get('group') or [rule.get('domain')], rule, archive)
        for exc in rule.get('exception') or []:
            domains = exc.get('domain')
            add(domains if isinstance(domains, list) else [domains], exc, archive)
    return out or None


@functools.cache
def bpc_rules():
    """{domain: rule} from the cached rules, downloaded again when older than BPC_UPDATE_DAYS
    (or from another BPC_SOURCE_URL). The old copy stays in use when a download fails."""
    if not BPC_SOURCE_URL:
        return {}
    path = os.path.expanduser(BPC_CACHE)
    try:
        with open(path, encoding='utf-8') as f:
            cached = json.load(f)
    except (OSError, ValueError):
        cached = {}
    if cached.get('source') == BPC_SOURCE_URL and time.time() - cached.get('fetched', 0) < BPC_UPDATE_DAYS * 86400:
        return cached.get('sites', {})
    sites = _bpc_download()
    if not sites:
        print('Could not update the bpc site rules' + (' — using the saved copy.' if cached.get('sites') else '.'),
              file=sys.stderr)
        return cached.get('sites', {})
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump({'source': BPC_SOURCE_URL, 'fetched': time.time(), 'sites': sites}, f)
    os.replace(tmp, path)
    return sites


def bpc_rule(url):
    """The bpc rule for url's domain or a parent domain, else {}."""
    host = urlparse(url).netloc.lower().split(':')[0].removeprefix('www.')
    rules = bpc_rules()
    parts = host.split('.')
    return next((rules[d] for d in ('.'.join(parts[i:]) for i in range(len(parts) - 1)) if d in rules), {})


def bpc_headers(rule):
    """The request headers a bpc rule asks for (a bot user agent, a referrer, a random IP)."""
    bots = {'googlebot': 'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)',
            'bingbot': 'Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)',
            'facebookbot': 'facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)'}
    headers = {}
    if rule.get('useragent') in bots:
        headers['User-Agent'] = bots[rule['useragent']]
        if rule['useragent'] == 'googlebot':
            headers.update({'Referer': 'https://www.google.com/', 'X-Forwarded-For': '66.249.66.1'})
    elif rule.get('useragent_custom') or rule.get('headers_custom'):
        if rule.get('useragent_custom'):
            headers['User-Agent'] = rule['useragent_custom']
        headers.update(rule.get('headers_custom') or {})
    elif rule.get('referer') or rule.get('referer_custom'):
        headers['Referer'] = rule.get('referer_custom') or {
            'google': 'https://www.google.com/', 'facebook': 'https://www.facebook.com/',
            'twitter': 'https://t.co/'}.get(rule['referer'], '')
    if rule.get('random_ip'):
        first = {'eu': 185, 'private_lan': 10}.get(rule['random_ip']) or random.choice([23, 45, 68, 73, 98, 104, 173])
        headers['X-Forwarded-For'] = f'{first}.' + '.'.join(str(random.randint(1, 254)) for _ in range(3))
    return {k: v for k, v in headers.items() if v}

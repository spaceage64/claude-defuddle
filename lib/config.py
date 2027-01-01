"""Settings (settings.py) and what follows from them: keys, user agents, paths."""

import os, re

from settings import *   # noqa: F403 (the user's settings, all of them)

BROWSER_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')

# defuddle.py: reruns and the links of a batch start it again
SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'defuddle.py')
HELPERS = os.path.join(os.path.dirname(SCRIPT), 'helpers')   # the scripts defuddle runs with uv, node, osascript


def _setting(var, value=''):
    """A setting kept out of this file: value when it is set here, else the environment variable
    var, else KEYS_FILE (lines like VAR=value, quotes optional), else ''."""
    if value:
        return value
    if os.environ.get(var):
        return os.environ[var]
    try:
        with open(os.path.expanduser(KEYS_FILE), encoding='utf-8') as f:
            m = re.search(rf'^\s*{var}\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^#\n]*))', f.read(), re.MULTILINE)
        if m:
            return next(g for g in m.groups() if g is not None).strip()
    except (OSError, TypeError):
        pass
    return ''


def _apikey(service, value=''):
    """API key for a service name such as 'Gemini' or 'Internet Archive': value when it is set in
    the settings, else the environment variable (GEMINI_API_KEY), else KEYS_FILE (lines like
    GEMINI_API_KEY=your-key), else ~/.claude/CLAUDE.md (**Gemini**: `your-key`), else ''."""
    if value or not service:
        return value
    var = re.sub(r'\W+', '_', service).upper() + '_API_KEY'
    if found := _setting(var):
        return found
    for path, pattern in [(os.path.expanduser('~/.claude/CLAUDE.md'), rf'\*\*{re.escape(service)}\*\*:\s*`([^`]+)`')]:
        try:
            with open(path, encoding='utf-8') as f:
                m = re.search(pattern, f.read(), re.IGNORECASE | re.MULTILINE)
            if m:
                return m.group(1)
        except OSError:
            pass
    return ''


# Derived from AI_LLM — not user-configured.
# Keys left '' above come from the environment, KEYS_FILE or ~/.claude/CLAUDE.md
GEMINI_API_KEY           = _apikey('Gemini', GEMINI_API_KEY)
OPENAI_API_KEY           = _apikey('OpenAI', OPENAI_API_KEY)
DATALAB_API_KEY          = _apikey('Datalab', DATALAB_API_KEY)
INTERNET_ARCHIVE_API_KEY = _apikey('Internet Archive', INTERNET_ARCHIVE_API_KEY)
CONTACT_NAME             = _setting('CONTACT_NAME', CONTACT_NAME)
CONTACT_EMAIL            = _setting('CONTACT_EMAIL', CONTACT_EMAIL)
# The user agent for scholarly APIs: with a mailto they serve the request from their faster pool
CRAWLER_AGENT = 'defuddle/1.0' + (f' (mailto:{CONTACT_EMAIL})' if CONTACT_EMAIL else '')
AI_API_KEY = {'gemini': GEMINI_API_KEY, 'openai': OPENAI_API_KEY}.get(AI_LLM, '')
# Tests (and a user in a hurry) can cap the wait for the user's browser or app: DEFUDDLE_BROWSER_WAIT
BROWSER_WAIT = int(os.environ.get('DEFUDDLE_BROWSER_WAIT') or BROWSER_WAIT)
# The longest an app (Podcasts, Spotify) is waited for while it loads something in the background, in
# seconds: every step goes on as soon as what it waits for is there, so this counts only when it never
# comes (tests shorten it: DEFUDDLE_APP_WAIT)
APP_WAIT = int(os.environ.get('DEFUDDLE_APP_WAIT') or 30)

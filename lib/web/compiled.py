"""defuddle-web: a compiled program that reads a web page the way fetch_article does, used instead
of the Python code when it is installed (next to defuddle.py, or named by DEFUDDLE_WEB). It
gets the settings and this run's state as JSON on stdin, prints its messages to stderr as the
Python code does, and answers with the page and the state it changed as JSON on stdout."""

import json, os, subprocess, sys, tempfile
from lib import config, jobs, paper_meta, state
from lib.web import bpc, handoff, http, imitate

# The settings the program uses
_SETTINGS = ('MIN_WORDS', 'SAFARI_LOAD', 'BROWSER_WAIT', 'CONTACT_NAME', 'CONTACT_EMAIL', 'INTERNET_ARCHIVE_API_KEY',
             'COMMON_CRAWL_INDEXES', 'WAYBACK_SAVE_WAIT', 'ENABLE_PAPER', 'ENABLE_PDF', 'BPC_SOURCE_URL', 'CRAWLER_AGENT')


def program():
    """The path of defuddle-web, or None when it isn't installed."""
    named = os.environ.get('DEFUDDLE_WEB')
    if named:
        return named
    path = os.path.join(os.path.dirname(config.SCRIPT), 'defuddle-web' + ('.exe' if sys.platform == 'win32' else ''))
    return path if os.path.isfile(path) else None


def fetch_article(path, url, only=None):
    """article.fetch_article done by the program at path: (d, used_method, target), the run's state
    updated as the Python code would, or None when the program fails (the Python code then reads
    the link)."""
    bpc.bpc_rules()   # brings the rules up to date; the program reads their cache
    fd, pdf_out = tempfile.mkstemp(prefix='defuddle-')
    os.close(fd)
    request = {'url': url, 'only': sorted(only) if only else None,
               'settings': {k: getattr(config, k) for k in _SETTINGS},
               'browser': list(imitate._browser()), 'helpers': config.HELPERS,
               'language': None if sys.platform == 'darwin' else imitate._language(),   # macOS: it asks itself
               'state': {'refresh_seen': sorted(state.refresh_seen), 'safari_loaded': sorted(state.safari_loaded),
                         'refused': state.refused, 'browser_warned': bool(imitate._browser_warned)},
               'pdf_out': pdf_out}
    had_slot = bool(jobs._SLOT)
    jobs._release_slot()   # it may wait for the user (a human check in Safari); no converting meanwhile
    sys.stderr.flush()
    try:
        r = subprocess.run([path, 'article'], input=json.dumps(request), stdout=subprocess.PIPE, text=True,
                           encoding='utf-8')
        answer = json.loads(r.stdout)
        if answer.get('pdf'):
            with open(pdf_out, 'rb') as f:
                got = answer['pdf']
                state.fetched_pdf[url] = http.Got(got['status'], got['url'], got['headers'], f.read(),
                                                  via=answer['method'] or '')
    except (OSError, ValueError, KeyError) as e:
        print(f'defuddle-web failed ({e}): reading it with the Python code.', file=sys.stderr)
        return None
    finally:
        os.remove(pdf_out)
        if had_slot:
            jobs._processing_slot()
    changed = answer['state']
    state.refused.clear()
    state.refused.update(changed['refused'])
    state.refresh_seen |= set(changed['refresh_seen'])
    state.safari_loaded |= set(changed['safari_loaded'])
    state.safari_pages.update(changed['safari_pages'])
    if changed['browser_warned'] and not imitate._browser_warned:
        imitate._browser_warned.append(1)
    if answer['target_pdf']:
        paper_meta._PDF_URLS.add(answer['target'])
    if answer['handoff']:
        handoff.open_for_user(url)
    return answer['page'], answer['method'], answer['target']

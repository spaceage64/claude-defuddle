"""defuddle-web: a compiled program that fetches links the way lib/web does (fetch_article,
fetch_pdf, fetch_page), writes a web page's note text (build_article) and saves notes with their images (save_note), used instead of the Python code when it is installed
(next to defuddle.py, or named by DEFUDDLE_WEB). It gets the settings and this run's state as
JSON on stdin, prints its messages to stderr as the Python code does, and answers with what it
found and the state it changed as JSON on stdout."""

import json, os, subprocess, sys, tempfile
from lib import config, jobs, paper_meta, state
from lib.web import handoff, http, imitate

# The settings the program uses
_SETTINGS = ('AI_API_KEY', 'AI_BASE_URL', 'AI_FALLBACK_MODEL', 'AI_LLM', 'AI_MODEL', 'AI_OLDER_MODELS', 'APP_WAIT', 'BPC_SOURCE_URL',
             'BPC_UPDATE_DAYS', 'BROWSER', 'BROWSER_WAIT', 'COLOR_FIGURES', 'COMMON_CRAWL_INDEXES', 'CONTACT_EMAIL',
             'CONTACT_NAME', 'CRAWLER_AGENT', 'DOWNLOADS_DIR', 'ENABLE_IMAGE_COMPRESSION', 'ENABLE_IMAGES', 'ENABLE_PAPER', 'ENABLE_PDF', 'FILENAME_WORDS',
             'GRAYSCALE_FIGURES', 'IMAGE_JOBS', 'INTERNET_ARCHIVE_API_KEY', 'INVERT_FIGURES', 'MIN_WORDS', 'SAFARI_LOAD',
             'SAVE_SUBFOLDER', 'VAULT_PATH', 'WAYBACK_SAVE_WAIT')


def program():
    """The path of defuddle-web, or None when it isn't installed or DEFUDDLE_WEB is set empty (the
    Python code only)."""
    if 'DEFUDDLE_WEB' in os.environ:
        return os.environ['DEFUDDLE_WEB'] or None
    path = os.path.join(os.path.dirname(config.SCRIPT), 'defuddle-web' + ('.exe' if sys.platform == 'win32' else ''))
    return path if os.path.isfile(path) else None


def call(program, command, waits=False, **fields):
    """Run command of the program (its path) with these request fields: its answer, with this run's
    state updated as the Python code would have changed it, or None when the program fails (the
    Python code then does it). waits: it may wait for the user (a human check in Safari), so this
    process lets go of its processing slot meanwhile."""
    request = {**fields, 'settings': {k: getattr(config, k) for k in _SETTINGS},
               'helpers': config.HELPERS,
               'language': None if sys.platform == 'darwin' else imitate._language(),   # macOS: it asks itself
               'state': {'refresh_seen': sorted(state.refresh_seen), 'safari_loaded': sorted(state.safari_loaded),
                         'refused': state.refused, 'browser_warned': bool(imitate._browser_warned)}}
    had_slot = waits and bool(jobs._SLOT)
    if had_slot:
        jobs._release_slot()
    sys.stderr.flush()
    try:
        r = subprocess.run([program, command], input=json.dumps(request), stdout=subprocess.PIPE, text=True,
                           encoding='utf-8')
        answer = json.loads(r.stdout)
        changed = answer['state']
    except (OSError, ValueError, KeyError) as e:
        print(f'defuddle-web failed ({e}): reading it with the Python code.', file=sys.stderr)
        return None
    finally:
        if had_slot:
            jobs._processing_slot()
    state.refused.clear()
    state.refused.update(changed['refused'])
    state.refresh_seen |= set(changed['refresh_seen'])
    state.safari_loaded |= set(changed['safari_loaded'])
    state.safari_pages.update(changed['safari_pages'])
    if changed['browser_warned'] and not imitate._browser_warned:
        imitate._browser_warned.append(1)
    return answer


def fetch_article(path, url, only=None):
    """article.fetch_article done by the program at path: (d, used_method, target), or None when
    the program fails."""
    fd, pdf_out = tempfile.mkstemp(prefix='defuddle-')
    os.close(fd)
    try:
        answer = call(path, 'article', waits=True, url=url, only=sorted(only) if only else None, pdf_out=pdf_out)
        if answer and answer['pdf']:
            with open(pdf_out, 'rb') as f:
                got = answer['pdf']
                state.fetched_pdf[url] = http.Got(got['status'], got['url'], got['headers'], f.read(),
                                                  via=answer['method'] or '')
    finally:
        os.remove(pdf_out)
    if answer is None:
        return None
    if answer['target_pdf']:
        paper_meta._PDF_URLS.add(answer['target'])
    if answer['handoff']:
        handoff.open_for_user(url)
    return answer['page'], answer['method'], answer['target']

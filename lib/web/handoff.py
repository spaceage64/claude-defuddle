"""The user's own browser: open the link, wait until it's loaded, saved or closed."""

import os, plistlib, re, subprocess, sys, time
from lib.config import SCRIPT, BROWSER_WAIT
from lib import jobs, vault
from lib.web import checks, imitate, ladder, safari, saved


def open_for_user(url):
    """The last step, when no step gets the link: open it in the user's browser and wait (BROWSER_WAIT)
    until they let it load there or save it, then go on with that (wait_in_browser). Returns when
    they close its tab or the time is up. In a run that already waited (DEFUDDLE_RERUN): only says so."""
    if os.environ.get('DEFUDDLE_RERUN'):
        print('What the browser gave can\'t be read either.', file=sys.stderr)
        return
    if checks.page_gone(url):
        print('The page doesn\'t exist (HTTP 404 on every step): not opening it in your browser.', file=sys.stderr)
        return
    if page := safari._SAFARI_PAGES.get(url):   # Safari had it: the user's browser wouldn't show more
        if page['state'] != 'check':   # (a check the user didn't pass has said so already)
            print(f'Safari couldn\'t load it either ({safari.safari_problem(url)}): not opening it in your browser.',
                  file=sys.stderr)
        return
    import webbrowser
    before = _site_tabs(url)   # the user's own tabs on its site, already open
    try:
        webbrowser.open(url)
    except Exception:
        pass
    home, folder = os.path.expanduser('~'), vault.downloads_dir()
    shown = '~' + folder[len(home):] if folder.startswith(home + os.sep) else folder
    limit = f'up to {BROWSER_WAIT // 60} min' if BROWSER_WAIT >= 120 else \
        f'up to {BROWSER_WAIT} s' if BROWSER_WAIT else 'with no time limit'
    print(f'Opened in your browser: {url}\n'
          + ('A hidden Safari window didn\'t get it either. Save it there: ' if url in safari._SAFARI_LOADED else
             'In Safari it is enough to let it load (scroll through it for its images). Otherwise save it there: '
             if sys.platform == 'darwin' else 'Save it there: ')
          + f'with the defuddle browser extension, or save the page (or the PDF) to {shown}.\n'
          f'Waiting for it ({limit}); closing its tab means it didn\'t load and ends the wait.',
          file=sys.stderr, flush=True)
    wait_in_browser(url, folder, before)


_BROWSER_APPS = {'safari': 'Safari', 'chrome': 'Google Chrome', 'edge': 'Microsoft Edge',
                 'brave': 'Brave Browser', 'chromium': 'Chromium'}   # whose tabs AppleScript can list


def _browser_tabs():
    """The addresses open in the default browser's tabs ([] when it isn't running), or None when
    they can't be read (not macOS, Firefox, no permission). A hidden window's tabs aren't listed."""
    app = _BROWSER_APPS.get(imitate._default_browser()[0]) if sys.platform == 'darwin' else None
    if not app:
        return None
    try:
        r = subprocess.run(['osascript', '-s', 's', '-e', f'if application "{app}" is running then '
                            f'tell application "{app}" to return URL of every tab of every window'],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return None if r.returncode else [s.replace('\\"', '"') for s in re.findall(r'"((?:[^"\\]|\\.)*)"', r.stdout)]


def _site_tabs(url):
    """How many of the browser's tabs are on url's site, or None when they can't be read."""
    tabs = _browser_tabs()
    return None if tabs is None else sum(safari._cache_key(t)[0] == safari._cache_key(url)[0] for t in tabs)


def _where_from(path):
    """The addresses macOS noted a download came from (the file, the page it was on), or []."""
    try:
        r = subprocess.run(['xattr', '-px', 'com.apple.metadata:kMDItemWhereFroms', path],
                           capture_output=True, text=True, timeout=10)
        return [u for u in plistlib.loads(bytes.fromhex(r.stdout.replace('\n', ' '))) if isinstance(u, str)] \
            if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError, plistlib.InvalidFileException):
        return []


def _saved_download(url, folder, since, sizes):
    """A page (.html, .webarchive) or PDF saved to folder since `since` from url's site, once it is
    complete (no partial download beside it, the same size as 2 s before), or None. Its site comes
    from the address in the saved page or the browser's where-from note; a file that names none counts."""
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    for name in names:
        path = os.path.join(folder, name)
        if not name.lower().endswith(saved._SAVED_PAGE + ('.pdf',)) or \
                any(n in names for n in (name + '.part', name + '.crdownload', name + '.download')):
            continue
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_mtime < since or not os.path.isfile(path):
            continue
        stable, sizes[name] = sizes.get(name) == st.st_size, st.st_size
        if not stable:
            continue
        try:
            sources = _where_from(path) if name.lower().endswith('.pdf') else [saved.read_saved_page(path)[1]]
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        sources = [s for s in sources if s]
        if not sources or any(safari._cache_key(s)[0] == safari._cache_key(url)[0] for s in sources):
            return path
    return None


def wait_in_browser(url, folder, before):
    """After the link opened in the user's browser: every 2 s, look for a new copy of it in Safari's
    cache (they let it load) and in folder (they saved it), and run defuddle again on it in this
    process: on the link (the cache step reads it) or on the saved file with --source. Returns when
    its tab is closed (the tabs on the link's site, more than `before` once it opened, are back to
    `before`), or after BROWSER_WAIT s (0: no limit)."""
    jobs._release_slot()   # no converting while waiting for the user
    start, sizes, seen = time.time(), {}, False
    old = (ladder._cached(url, 0) or {}).get('body')   # a copy the steps already found unusable

    def found():
        got = ladder._cached(url, 0)
        if got and got['body'] != old and not checks.blocked(got):
            _rerun(url, 'Safari has it now')
        if saved := _saved_download(url, folder, start, sizes):
            _rerun(saved, f'Saved: {saved}', source=url)

    while not BROWSER_WAIT or time.time() < start + BROWSER_WAIT:
        time.sleep(2)
        found()
        tabs = _site_tabs(url)
        if tabs is not None and before is not None and tabs > before:
            seen = True
        elif seen and tabs is not None:
            time.sleep(3)   # a download just started may still be finishing
            found()
            print('Its tab was closed: going on without it.', file=sys.stderr, flush=True)
            return
    print('Nothing came in from the browser in time: going on without it.', file=sys.stderr, flush=True)


def _rerun(link, why, source=None):
    """Run defuddle again in this process on link (the same arguments, the link replaced; source: as
    --source), now that the browser has it. Doesn't return."""
    argv = sys.argv[1:]
    i = argv.index(_RAW_URL) if _RAW_URL in argv else 0
    argv[i:i + 1] = [link] + (['--source', source] if source else [])
    print(f'{why}: reading it again...', file=sys.stderr, flush=True)
    sys.stdout.flush()
    os.environ['DEFUDDLE_RERUN'] = '1'
    os.execv(sys.executable, [sys.executable, SCRIPT] + argv)


_RAW_URL = None   # the link as given (main), replaced by _rerun

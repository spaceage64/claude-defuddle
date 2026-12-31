"""Apple Podcasts episodes and their transcripts."""

import glob, json, os, re, subprocess, sys, time
from datetime import datetime, timezone
from lib import jobs, llm, notes, programs, vault, yt
from lib.web import compiled, http


# ── Apple Podcasts ────────────────────────────────────────────────────────────

PODCASTS_LIBRARY = os.path.expanduser(
    '~/Library/Group Containers/243LU875E5.groups.com.apple.podcasts'
)


def is_apple_podcast(url):
    return 'podcasts.apple.com' in url


def apple_podcast_id(url):
    """Extract the episode ID from the ?i= query parameter."""
    m = re.search(r'[?&]i=(\d+)', url)
    return int(m.group(1)) if m else None


def apple_show_id(url):
    """Extract the show ID from the /id{N} path component."""
    m = re.search(r'/id(\d+)', url)
    return int(m.group(1)) if m else None


# Podcasts' web cache (URLCache): Cache.db names, per address fetched, the file in fsCachedData/ that
# holds the answer. A transcript the app just loaded is there at once; the app moves it to
# PODCASTS_LIBRARY's TTML folder later, or not at all, and the web cache keeps only a few
PODCASTS_WEB_CACHE = os.path.expanduser('~/Library/Containers/com.apple.podcasts/Data/Library/Caches/com.apple.podcasts')


def find_podcast_ttml(episode_id):
    """Find the local TTML transcript file for an episode by its ID: in the app's TTML folder, else
    in its web cache."""
    pattern = os.path.join(PODCASTS_LIBRARY, '**', f'*{episode_id}*.ttml')
    files = sorted(glob.glob(pattern, recursive=True))
    return files[0] if files else _web_cache_ttml(episode_id)


def _web_cache_ttml(episode_id):
    """The newest transcript of the episode in Podcasts' web cache, or None."""
    import sqlite3
    db = os.path.join(PODCASTS_WEB_CACHE, 'Cache.db')
    if not os.path.exists(db):
        return None
    try:
        conn = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
        try:
            rows = conn.execute(
                'SELECT d.receiver_data FROM cfurl_cache_response r '
                'JOIN cfurl_cache_receiver_data d ON d.entry_ID = r.entry_ID '
                'WHERE instr(r.request_key, ?) > 0 AND d.isDataOnFS = 1 ORDER BY r.time_stamp DESC',
                (f'/transcript_{episode_id}.ttml',)).fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    for (name,) in rows:
        name = name.decode('utf-8', errors='replace') if isinstance(name, bytes) else str(name)
        path = os.path.join(PODCASTS_WEB_CACHE, 'fsCachedData', os.path.basename(name))
        try:
            with open(path, 'rb') as f:
                if f.read(200).lstrip().startswith(b'<tt'):
                    return path
        except OSError:
            continue
    return None


# ── The app loads a transcript ────────────────────────────────────────────────

def _app(mode, *args, timeout=90):
    """Run helpers/podcasts_transcript.applescript in mode: its output, or None when it fails (no
    permission to control the app: System Settings > Privacy & Security > Accessibility)."""
    try:
        r = subprocess.run(['osascript', programs.helper('podcasts_transcript.applescript'), mode, *args],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.rstrip('\n') if r.returncode == 0 else None


def _wait_for_ttml(episode_id, seconds):
    """The episode's transcript once it is cached, waiting up to seconds; or None."""
    end = time.time() + seconds
    while True:
        if path := find_podcast_ttml(episode_id):
            return path
        if time.time() >= end:
            return None
        time.sleep(0.5)


def _catalog_gone(episode_id):
    """Whether Apple's catalog answered the app's lookup of the episode with 'not found' (a link to an
    episode that doesn't exist, or no longer does): its newest answer in the web cache."""
    import sqlite3
    db = os.path.join(PODCASTS_WEB_CACHE, 'Cache.db')
    try:
        conn = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
        try:
            row = conn.execute(
                'SELECT d.isDataOnFS, d.receiver_data FROM cfurl_cache_response r '
                'JOIN cfurl_cache_receiver_data d ON d.entry_ID = r.entry_ID '
                'WHERE instr(r.request_key, ?) > 0 ORDER BY r.time_stamp DESC LIMIT 1',
                (f'/podcast-episodes/{episode_id}?',)).fetchone() if os.path.exists(db) else None
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    if not row:
        return False
    data = row[1] if isinstance(row[1], bytes) else str(row[1] or '').encode()
    if row[0]:
        try:
            with open(os.path.join(PODCASTS_WEB_CACHE, 'fsCachedData', os.path.basename(data.decode())), 'rb') as f:
                data = f.read()
        except OSError:
            return False
    try:
        answer = json.loads(data)
    except ValueError:
        return False
    return isinstance(answer, dict) and any(e.get('status') == '404' for e in answer.get('errors') or [])


def load_in_app(url, episode_id):
    """The episode's transcript, loaded by the Podcasts app in the background (macOS): the episode
    opened (the app launched hidden when it isn't running), its page scrolled to the Transcript link
    and the link pressed; then the app put back as it was: quit when it wasn't running, else back on
    the user's page (Back pressed only over pages this opened, each checked) and hidden again when it
    was. A second try when the first is disturbed (the user clicked in the app). (the transcript's path
    or None, why not: 'gone' (no such episode), 'no link' (its page shows no transcript), 'failed')."""
    state = _app('state', timeout=30)
    if state is None:
        return None, 'failed'
    running, hidden, front, start = (state.split('\n') + [''] * 4)[:4]
    running, hidden = running == 'true', hidden == 'true'
    print('Loading its transcript in the Podcasts app, in the background...', file=sys.stderr, flush=True)
    link, found, why = re.sub(r'^https://', 'podcasts://', url), None, 'failed'
    for _ in range(2):
        page = _app('open', link)
        if not running or hidden:
            _app('hide')
        gone = _catalog_gone(episode_id)
        pressed = _app('press') if page and page != start and not gone else None
        if pressed == 'pressed':
            found = _wait_for_ttml(episode_id, 15)
        why = 'gone' if gone else 'no link' if pressed == 'no link' else 'failed'
        disturbed = False
        if running:   # back to the user's page, only over the pages this opened
            title, ours = (_app('state', timeout=30) or '').split('\n')[-1], {page, f'{page} - Transcript'}
            for _ in range(3):
                if title == start or title not in ours:
                    break
                title = _app('back') or ''
            disturbed = title != start
        if found or why != 'failed' or not disturbed:
            break
    if not running:
        _app('quit')
    elif front and front != 'Podcasts':
        _app('focus', front)
    return found, None if found else why


def _get_transcript(url, episode_id):
    """The episode's transcript cached by the Podcasts app: loaded there in the background, else (the
    app can't be controlled) the user asked to open it there, and waited for (BROWSER_WAIT). Its path,
    None, or False when there is none to get (said why)."""
    from lib.config import BROWSER_WAIT
    path, why = load_in_app(url, episode_id)
    if path:
        return path
    if why == 'gone':
        print('Apple Podcasts doesn\'t know this episode (not found in its catalog).', file=sys.stderr)
        return False
    if why == 'no link':
        print('Its page in the Podcasts app shows no Transcript: this episode seems to have none.', file=sys.stderr)
        return False
    link = re.sub(r'^https://', 'podcasts://', url)
    _app('open', link)
    _app('activate')
    limit = f' (up to {BROWSER_WAIT // 60} min)' if BROWSER_WAIT >= 120 else f' (up to {BROWSER_WAIT} s)' if BROWSER_WAIT else ''
    print(f'Opened in the Podcasts app: {link}\n'
          f'Scroll down its page and click Transcript; defuddle goes on once it has loaded{limit}.',
          file=sys.stderr, flush=True)
    for _ in jobs.wait_for_user():
        if path := find_podcast_ttml(episode_id):
            print('The transcript has loaded: reading it...', file=sys.stderr, flush=True)
            return path
    return None


def save_podcast(url, args):
    """Apple Podcasts: local TTML transcript, no HTTP cascade needed → transcripts/. One the app
    hasn't cached yet is loaded there first (macOS)."""
    episode_id = apple_podcast_id(url)
    if episode_id and sys.platform == 'darwin' and not find_podcast_ttml(episode_id):
        if _get_transcript(url, episode_id) is False:
            return
    if (program := compiled.program()) and (answer := compiled.call(
            program, 'podcast', url=url, category=args.category, project=args.project, created=args.created,
            filename=args.filename, read_only=notes.read_only(args))):
        print(answer['stdout'], end='')   # defuddle-web: the same, in Rust
        return
    episode_id = apple_podcast_id(url)
    ttml_path  = find_podcast_ttml(episode_id) if episode_id else None
    if not ttml_path:
        deep_link = re.sub(r'^https://', 'podcasts://', url)
        print(
            f'Podcast transcript not found locally.\n'
            f'Open the episode in the Podcasts app and view its transcript:\n\n'
            f'  {deep_link}\n\n'
            f'Once the transcript has loaded, re-run this command.',
            file=sys.stderr
        )
        return
    if notes.read_only(args):
        for chunk in parse_ttml(ttml_path):
            speaker_label = re.sub(r'SPEAKER_(\d+)', r'Speaker \1', chunk['speaker'])
            print(f'[{yt.fmt_tc(chunk["time"])}] **{speaker_label}:** {chunk["text"]}')
        return
    meta  = get_podcast_metadata(episode_id, apple_show_id(url))
    show  = meta.get('show', '')
    title = meta.get('title', '')
    # Strip words containing digits (e.g. "S10E5", "256") from episode title
    cleaned_title = ' '.join(w for w in title.split() if not re.search(r'\d', w)).strip()
    show_slug = jobs.in_background(vault.generate_filename, show, max_words=2) if show and not args.filename else None
    ep_slug   = None if args.filename else jobs.in_background(vault.generate_filename, cleaned_title or title)
    # Canonical URL: keep only ?i= param
    clean_pod_url = re.sub(r'[?&]i=(\d+).*', r'?i=\1', url)
    note = build_apple_podcast(clean_pod_url, args.project, args.created, ttml_path, meta=meta)
    filename = '-'.join(f.result() for f in (show_slug, ep_slug) if f) or args.filename
    notes.save_note(note, args, 'transcripts', filename, source_url=url)

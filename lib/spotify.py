"""Spotify episodes: the transcript Spotify's player fetched when the user opened its Transcript tab
(in Safari's cache or the Spotify app's, macOS), else a page they saved from their browser."""

import base64, glob, gzip, html, json, os, re, subprocess, sys, time, zlib
from lib import jobs, llm, notes, programs, vault, yt
from lib.web import compiled, handoff, http, safari


_EPISODE = re.compile(r'https?://open\.spotify\.com/(?:intl-[\w-]+/)?episode/([A-Za-z0-9]{22})')


def is_spotify_episode(url):
    return bool(url and _EPISODE.match(url))


def episode_url(url):
    """The episode's plain link, without the language part and the tracking parameters."""
    return f'https://open.spotify.com/episode/{_EPISODE.match(url).group(1)}'


# ── The transcript Spotify's player fetched ───────────────────────────────────

def _transcript_address(episode_id):
    """A pattern for the address Spotify's player fetches an episode's transcript from."""
    return re.compile(r'/transcript-read-along/v2/episode/' + episode_id + r'(?:\?|$)')


# The Spotify app's web cache (Chromium's 'simple' cache): one file <hash>_0 per resource: a header
# (8-byte magic, version, key length, key hash, padding: 24 bytes), the key (ending in the URL), the
# body, an end record (its 8-byte magic, then 16 bytes), then the response's headers, \0-separated.
SPOTIFY_APP_CACHE = '~/Library/Caches/com.spotify.client/*/Cache/Cache_Data/*_0'
_SIMPLE_MAGIC, _SIMPLE_END = bytes.fromhex('305c72a71b6dfbfc'), bytes.fromhex('d8410d97456ffaf4')


def _decoded(body, encoding):
    """body without its content encoding (zstd, gzip, deflate, none), or None."""
    try:
        if encoding in ('', 'identity'):
            return body
        if encoding in ('gzip', 'x-gzip'):
            return gzip.decompress(body)
        if encoding == 'deflate':
            return zlib.decompress(body)
        if encoding == 'zstd':
            try:
                from compression import zstd   # Python 3.14+
                return zstd.decompress(body)
            except ImportError:
                r = subprocess.run(['zstd', '-dcq'], input=body, capture_output=True, timeout=30)
                return r.stdout if r.returncode == 0 else None
    except (OSError, ValueError, EOFError, zlib.error, subprocess.SubprocessError):
        pass
    return None


def _app_cache(address, since=0):
    """The body of the newest resource in the Spotify app's web cache whose URL matches address,
    or None. since: only files written since then (a time)."""
    entries = []
    for path in glob.glob(os.path.expanduser(SPOTIFY_APP_CACHE)):
        try:
            entries.append((os.path.getmtime(path), path))
        except OSError:
            pass
    for _, path in sorted((e for e in entries if e[0] >= since), reverse=True):
        try:
            with open(path, 'rb') as f:
                head = f.read(24)
                if head[:8] != _SIMPLE_MAGIC:
                    continue
                key = f.read(int.from_bytes(head[12:16], 'little'))
                if not address.search(key.decode('utf-8', errors='replace')):
                    continue
                rest = f.read()
        except OSError:
            continue
        end = rest.find(_SIMPLE_END)
        if end < 0:
            continue
        m = re.search(rb'\x00content-encoding:([^\x00]*)', rest[end:], re.I)
        body = _decoded(rest[:end], m.group(1).decode('latin-1').strip().lower() if m else '')
        if body is not None:
            return body
    return None


def cached_transcript(episode_id, since=0):
    """The transcript (Spotify's JSON) its player fetched for the episode, from Safari's cache or the
    Spotify app's (macOS), or None. since: only what was written since then."""
    if sys.platform != 'darwin':
        return None
    address = _transcript_address(episode_id)
    for body in (safari.cache_bodies(lambda u: 'it' if address.search(u) else None, since).get('it'),
                 _app_cache(address, since)):
        try:
            data = json.loads(body) if body else None
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get('section'), list):
            return data
    return None


def episode_details(url):
    """What Spotify's public episode page tells about the episode: {title, show, publisher,
    description, duration, published, image}, or {} when it can't be read."""
    try:
        page = http.curl(url).stdout.decode('utf-8', errors='replace')
        m = re.search(r'<script\b[^>]*id="initialState"[^>]*>([^<]+)</script>', page)
        state = json.loads(base64.b64decode(m.group(1))) if m else {}
    except (OSError, ValueError):
        return {}
    ep = state.get('entities', {}).get('items', {}).get(f'spotify:episode:{_EPISODE.match(url).group(1)}')
    if not ep:
        return {}
    show = ((ep.get('showOrAudiobook') or {}).get('data') or {})
    images = sorted((ep.get('coverArt') or {}).get('sources') or [], key=lambda s: s.get('width') or 0)
    ms = (ep.get('duration') or {}).get('totalMilliseconds')
    return {
        'title':       ep.get('name') or '',
        'show':        show.get('name') or '',
        'publisher':   (show.get('publisher') or {}).get('name') or '',
        'description': notes.description_md(ep.get('htmlDescription') or '') or ep.get('description') or '',
        'duration':    ms // 1000 if ms else None,
        'published':   ((ep.get('releaseDate') or {}).get('isoString') or '')[:10],
        'image':       images[-1]['url'] if images else '',
    }


def _panel(page):
    """The transcript tab's HTML in a saved episode page, or None when it isn't open there."""
    m = re.search(r'<div\b[^>]*\bid="transcript-panel"[^>]*>', page)
    if not m:
        return None
    depth = 1
    for tag in re.finditer(r'<(/?)div\b[^>]*?(/?)>', page[m.end():]):
        if tag.group(2):
            continue
        depth += -1 if tag.group(1) else 1
        if not depth:
            return page[m.end():m.end() + tag.start()]
    return page[m.end():]


def parse_transcript(page):
    """[(label, [lines])] of the transcript in a saved episode page: a label is a speaker
    ('Speaker 1') or, where a chapter starts, its title (('chapter', title) then). None when the page
    doesn't hold the transcript (its tab wasn't opened before saving)."""
    panel = _panel(page)
    if panel is None:
        return None
    turns = []
    for attrs, text in re.findall(r'<span\b([^>]*)>([^<]*)</span>', panel):
        text = html.unescape(text).replace('\xa0', ' ').strip()
        if not text:
            continue
        if 'dir="auto"' in attrs:    # what was said
            if not turns:
                turns.append(('', []))
            turns[-1][1].append(text)
        elif 'marginal' in attrs:    # who said it, or a chapter title where a chapter starts
            turns.append((text if re.fullmatch(r'\S+ \d+', text) else ('chapter', text), []))
    return turns if any(lines for _, lines in turns) else None


LINES_PER_PARAGRAPH = 5


def transcript_md(turns):
    """The transcript as Markdown: a paragraph per 5 lines of a turn, the speaker in bold before its
    first one, and a ### heading per chapter."""
    out = []
    for label, lines in turns:
        speaker = ''
        if isinstance(label, tuple):
            out.append(f'### {label[1]}')
        elif label:
            speaker = f'**{label}:** '
        for i in range(0, len(lines), LINES_PER_PARAGRAPH):
            out.append(speaker + ' '.join(lines[i:i + LINES_PER_PARAGRAPH]))
            speaker = ''
    return '\n\n'.join(out)


def timed_chunks(data):
    """[{chapter}] or [{speaker, time, text, music}] of Spotify's transcript JSON: up to 5 sentences
    per chunk, a new one at each title. A title is a speaker ('Speaker 1'), a chapter where one
    starts, or empty (a new paragraph, its speaker not known)."""
    chunks, current, speaker = [], None, ''
    for section in data.get('section') or []:
        if not isinstance(section, dict):
            continue
        start = section.get('startMs') or 0
        if 'title' in section:
            title = ((section.get('title') or {}).get('title') or '').strip()
            current, speaker = None, title if re.fullmatch(r'\S+ \d+', title) else ''
            if title and not speaker:
                chunks.append({'chapter': title})
        elif 'musicClosedCaption' in section:
            current = None
            text = ((section.get('musicClosedCaption') or {}).get('text') or '').strip()
            if text:
                chunks.append({'speaker': '', 'time': start // 1000, 'text': f'*{text}*', 'music': True})
        elif 'text' in section:
            sentence = ((section.get('text') or {}).get('sentence') or {})
            text = (sentence.get('text') or '').strip()
            if not text:
                continue
            if current is None or current['n'] == LINES_PER_PARAGRAPH:
                current = {'speaker': speaker, 'time': (sentence.get('startMs') or start) // 1000, 'text': '', 'n': 0}
                chunks.append(current)
            current['text'] += (' ' if current['text'] else '') + text
            current['n'] += 1
    return chunks


def timed_md(chunks, url=None):
    """The timed transcript as Markdown: [**M:SS**](link to that moment) **Speaker 1:** text, and a
    ### heading per chapter; without url, [M:SS] (printed)."""
    out = []
    for c in chunks:
        if 'chapter' in c:
            out.append(f'### {c["chapter"]}')
            continue
        tc = yt.fmt_tc(c['time'])
        speaker = f' **{c["speaker"]}:**' if c['speaker'] else ''
        out.append((f'[**{tc}**]({url}?t={c["time"]})' if url else f'[{tc}]') + f'{speaker} {c["text"]}')
    return '\n\n'.join(out)


def build_spotify(url, created, transcript_body, words, meta):
    """An Obsidian note for a Spotify episode from its transcript (Markdown) and its details."""
    title, show = meta.get('title', ''), meta.get('show', '')
    author = meta.get('publisher', '') or show
    desc = yt.strip_timecode_lines(meta.get('description', ''))
    duration = yt.fmt_tc(meta['duration']) if meta.get('duration') else ''

    content = f'Description:\n{desc}\n\nTranscript:\n{transcript_body}'
    ai_desc, ai_summary, ai_tags, _ = llm.ai_enrich(title, author, content)

    transcript_body = notes.link_safe_headings(transcript_body)
    contents = notes.build_index(transcript_body) or '[Chapters to be added]'
    fm = notes.build_frontmatter(created, ai_tags, [
        notes.frontmatter_field('title',     title),
        f'description: {notes.yaml_str(ai_desc or "[Description to be added]")}',
        notes.frontmatter_url(url),
        notes.frontmatter_field('show',      show),
        notes.frontmatter_field('published', meta.get('published', '')),
        notes.frontmatter_field('site',      'Spotify'),
        notes.frontmatter_field('duration',  duration),
        notes.frontmatter_field('words',     words, quote=False) if words else None,
        notes.method_field('podcast'),
    ])
    episode_art = f'\n![Episode art]({meta["image"]})\n' if meta.get('image') else ''
    return f"""{fm}

---

# {notes.md_title(title)}

## Summary

{ai_summary or '[Summary to be added]'}

## Description
{episode_art}
{desc}

{notes._toc_section(contents)}

## Transcript

{transcript_body}
"""


def _save(url, args, body, words):
    """The episode's note from its transcript (Markdown, words in it) → transcripts/."""
    meta = episode_details(url)
    show, title = meta.get('show', ''), meta.get('title', '')
    cleaned_title = ' '.join(w for w in title.split() if not re.search(r'\d', w)).strip()
    show_slug = jobs.in_background(vault.generate_filename, show, max_words=2) if show and not args.filename else None
    ep_slug = None if args.filename else jobs.in_background(vault.generate_filename, cleaned_title or title)
    note = build_spotify(url, args.created, body, words, meta)
    filename = '-'.join(f.result() for f in (show_slug, ep_slug) if f) or args.filename
    notes.save_note(note, args, 'transcripts', filename, source_url=url)


def save_spotify_page(path, page, url, args, since=0):
    """A Spotify episode → transcripts/ (or printed): from the transcript its player fetched (with
    times), else from the page the user saved with its Transcript tab open (path: that file, page:
    its HTML; None when there is none). since: only a transcript fetched since then."""
    if (program := compiled.program()) and (answer := compiled.call(
            program, 'spotify', path=path, page=page, url=url, since=since, category=args.category,
            project=args.project, created=args.created, filename=args.filename, read_only=notes.read_only(args))):
        print(answer['stdout'], end='')   # defuddle-web: the same, in Rust
        return
    episode_id, url = _EPISODE.match(url).group(1), episode_url(url)
    if data := cached_transcript(episode_id, since):
        chunks = timed_chunks(data)
        if notes.read_only(args):
            print(timed_md(chunks))
            return
        words = sum(len(c['text'].split()) for c in chunks if 'text' in c and not c.get('music'))
        return _save(url, args, timed_md(chunks, url), words)
    turns = parse_transcript(page) if page is not None else None
    if not turns:
        if path:
            print(f'{path} doesn\'t hold the episode\'s transcript: open its Transcript tab in Spotify\'s '
                  f'web player (logged in) before saving the page.', file=sys.stderr)
        return
    if notes.read_only(args):
        print(transcript_md(turns))
        return
    _save(url, args, transcript_md(turns), sum(len(line.split()) for _, lines in turns for line in lines))


def _has_transcript(url, since):
    """Whether the transcript Spotify's player fetched for url is in a cache (since then)."""
    if program := compiled.program():
        answer = compiled.call(program, 'spotify-cached', url=url, since=since)
        if answer is not None:
            return answer['found']
    return cached_transcript(_EPISODE.match(url).group(1), since) is not None


SPOTIFY_APPS = ['/Applications/Spotify.app', '~/Applications/Spotify.app']


# ── The Spotify app loads a transcript ────────────────────────────────────────

def _app(mode, *args, timeout=60):
    """Run helpers/spotify_transcript.js in mode: its output, or None when it fails (no permission
    to control the app: System Settings > Privacy & Security > Accessibility)."""
    try:
        r = subprocess.run(['osascript', '-l', 'JavaScript', programs.helper('spotify_transcript.js'), mode, *args],
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.rstrip('\n') if r.returncode == 0 else None


def load_in_app(url):
    """The episode's transcript, loaded by the Spotify app while it stays out of the way (macOS): the
    episode opened (Spotify comes to the front by itself, and is sent back the moment its page has
    the Transcript tab: Chromium builds the page's tree only while it is shown), the tab pressed
    with Spotify hidden or behind, the transcript waited for in its cache; then the app put back:
    Back to the user's page (pressed once: only the episode's page was opened), or quit when it
    wasn't running. (whether the transcript came, why not: 'none' (the episode's page has no
    Transcript tab), 'failed' (Spotify can't be controlled, or it never came))."""
    from lib.config import APP_WAIT
    state = _app('state', timeout=30)
    if state is None:
        return False, 'failed'
    running, hidden, front, before = (state.split('\n') + [''] * 4)[:4]
    running, hidden = running == 'true', hidden == 'true'
    # the episode's title: its page may be the one Spotify shows already (a link copied from there)
    title = (episode_details(url) or {}).get('title', '')
    print('Loading its transcript in the Spotify app (it shows for a moment)...', file=sys.stderr, flush=True)
    start = time.time()
    link = 'spotify:episode:' + _EPISODE.match(url).group(1)
    opened = (_app('open', link, 'true' if hidden or not running else 'false', front or '0', str(APP_WAIT),
                   before, title, timeout=APP_WAIT + 30) or 'failed').split('\n')
    found, why = False, 'none' if opened[0] == 'none' else 'failed'
    if opened[0] in ('pressed', 'selected'):
        # a tab that was open already fetches nothing new: then the transcript it fetched before
        since, end = start - 5 if opened[0] == 'pressed' else 0, time.time() + APP_WAIT
        while not (found := _has_transcript(url, since)) and time.time() < end:
            time.sleep(0.25)
    # Back only over a page this opened: not when Spotify showed the episode already
    if running and opened[0] in ('pressed', 'selected', 'none') and len(opened) > 1 and opened[1] != before:
        _app('back', opened[1], str(APP_WAIT), timeout=APP_WAIT + 30)
    _app('release')
    if not running:
        _app('quit')
    return found, None if found else why


def save_spotify(url, args):
    """A Spotify episode link. Spotify shows a transcript only when its Transcript tab is opened, in
    the app or the logged-in web player: one that was opened already is read from the cache (macOS);
    otherwise the episode opens in the Spotify app (macOS, when installed) or the user's browser,
    and defuddle waits until the tab's transcript is in a cache or the page is saved to Downloads."""
    if (program := compiled.program()) and (answer := compiled.call(
            program, 'spotify-link', waits=True, url=url, category=args.category, project=args.project,
            created=args.created, filename=args.filename, read_only=notes.read_only(args))):
        print(answer['stdout'], end='')   # defuddle-web: the same, in Rust
        if again := answer.get('rerun'):   # the page the user saved: defuddle runs again on it
            handoff._rerun(again['link'], again['why'], source=again['source'])
        return
    url = episode_url(url)
    if _has_transcript(url, 0):
        return save_spotify_page(None, None, url, args)
    if os.environ.get('DEFUDDLE_RERUN'):
        print('The saved page can\'t be read either.', file=sys.stderr)
        return
    app = sys.platform == 'darwin' and any(os.path.isdir(os.path.expanduser(a)) for a in SPOTIFY_APPS)
    home, folder = os.path.expanduser('~'), vault.downloads_dir()
    shown = '~' + folder[len(home):] if folder.startswith(home + os.sep) else folder
    before = None if app else handoff._site_tabs(url)
    if app:
        found, why = load_in_app(url)
        if found:
            print('The transcript has loaded: reading it...', file=sys.stderr, flush=True)
            return save_spotify_page(None, None, url, args)
        if why == 'none':
            print('Its page in the Spotify app shows no Transcript: this episode seems to have none.', file=sys.stderr)
            return
    start = time.time()
    if app:
        subprocess.run(['open', 'spotify:episode:' + _EPISODE.match(url).group(1)], capture_output=True)
        print(f'Opened in the Spotify app: {url}\n'
              'Open the episode\'s Transcript tab there; defuddle goes on once it has loaded.', file=sys.stderr, flush=True)
    else:
        import webbrowser
        try:
            webbrowser.open(url)
        except Exception:
            pass
        print(f'Opened in your browser: {url}\n'
              'Spotify shows an episode\'s transcript only in its web player, logged in. Open the episode\'s '
              'Transcript tab' + (': in Safari that is enough. In another browser, save the page then to '
                                  f'{shown} (Save Page As, Webpage Complete).\n' if sys.platform == 'darwin' else
                                  f', then save the page to {shown} (Save Page As, Webpage Complete).\n')
              + 'Waiting for it; closing its tab ends the wait.', file=sys.stderr, flush=True)
    sizes, seen = {}, False
    for _ in jobs.wait_for_user():
        if _has_transcript(url, start - 5):
            print('The transcript has loaded: reading it...', file=sys.stderr, flush=True)
            return save_spotify_page(None, None, url, args)
        if app:
            continue
        if saved := handoff._saved_download(url, folder, start, sizes):
            handoff._rerun(saved, f'Saved: {saved}', source=url)
        tabs = handoff._site_tabs(url)
        if tabs is not None and before is not None and tabs > before:
            seen = True
        elif seen and tabs is not None:
            print('Its tab was closed: going on without it.', file=sys.stderr, flush=True)
            return
    print('Nothing came in in time: going on without it.', file=sys.stderr, flush=True)

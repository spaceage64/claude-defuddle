"""Apple Podcasts episodes and their transcripts."""

import glob, json, os, re, subprocess, sys, time
from datetime import datetime, timezone
from lib import jobs, llm, notes, programs, vault, yt
from lib.config import APP_WAIT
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


def parse_ttml(ttml_path):
    """Parse Apple Podcasts TTML transcript into [{speaker, text, time}] list.

    Parses at the sentence-span level (each <span podcasts:unit="sentence"> has its
    own begin timestamp) and groups ~5 consecutive sentences per chunk, splitting on
    speaker changes. This handles both multi-paragraph files (one <p> per utterance)
    and single-paragraph files (one <p> for the whole episode).
    """
    import xml.etree.ElementTree as ET
    NS_TT  = 'http://www.w3.org/ns/ttml'
    NS_TTM = 'http://www.w3.org/ns/ttml#metadata'
    NS_POD = 'http://podcasts.apple.com/transcript-ttml-internal'
    SENTENCES_PER_CHUNK = 5
    tree = ET.parse(ttml_path)
    root = tree.getroot()
    # spaceBetweenWords="false": each word holds the space before it (' Tim.')
    glue = '' if (root.find(f'{{{NS_TT}}}body') is not None and
                  root.find(f'{{{NS_TT}}}body').get(f'{{{NS_POD}}}spaceBetweenWords') == 'false') else ' '

    # Collect all sentences with speaker and begin time
    sentences = []
    for p in root.iter(f'{{{NS_TT}}}p'):
        speaker = p.get(f'{{{NS_TTM}}}agent', '')
        for span in p:
            if span.get(f'{{{NS_POD}}}unit') != 'sentence':
                continue
            begin_str = span.get('begin') or p.get('begin') or '0'
            begin = yt.ttml_time_to_seconds(begin_str)
            words = [s.text for s in span
                     if s.get(f'{{{NS_POD}}}unit') == 'word' and s.text]
            text = glue.join(words).strip()
            if text:
                sentences.append({'speaker': speaker, 'text': text, 'time': begin})

    # Group into chunks, splitting on speaker changes and at SENTENCES_PER_CHUNK
    chunks = []
    i = 0
    while i < len(sentences):
        current_speaker = sentences[i]['speaker']
        group = []
        while i < len(sentences) and len(group) < SENTENCES_PER_CHUNK and sentences[i]['speaker'] == current_speaker:
            group.append(sentences[i])
            i += 1
        if group:
            chunks.append({
                'speaker': group[0]['speaker'],
                'text': ' '.join(s['text'] for s in group),
                'time': group[0]['time'],
            })
    return chunks


def get_podcast_metadata(episode_id, url=None, open_app=True):
    """The episode's details: from the Podcasts library (MTLibrary.sqlite), else from Apple's catalog
    answer the app cached when it showed the episode (any episode, followed or not, old or new),
    else (macOS, open_app) the episode opened in the app in the background for that answer; {} when
    none has it."""
    import sqlite3

    # 1. Try local SQLite
    db_path = os.path.join(PODCASTS_LIBRARY, 'Documents', 'MTLibrary.sqlite')
    row = None
    if os.path.exists(db_path):
        # Title, description and duration moved over app versions (ZCLEANEDTITLE, ZITUNESSUBTITLE and
        # ZDURATION on the episode before 2026); a layout this doesn't know falls back to the catalog below
        try:
            conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
            try:
                row = conn.execute('''
                    SELECT COALESCE(e.ZTITLE, e.ZITUNESTITLE), e.ZAUTHOR, d.ZPLAINTEXT,
                           m.ZDURATION, e.ZPUBDATE, e.ZGUID,
                           p.ZTITLE, p.ZFEEDURL, p.ZSTORECLEANURL,
                           e.ZSEASONNUMBER, e.ZEPISODENUMBER,
                           d.ZTEXT, COALESCE(e.ZARTWORKTEMPLATEURL, p.ZARTWORKTEMPLATEURL)
                    FROM ZMTEPISODE e
                    JOIN ZMTPODCAST p ON e.ZPODCAST = p.Z_PK
                    LEFT JOIN ZMTEPISODEDESCRIPTION d ON d.Z_PK = e.ZDESCRIPTIONOBJECT
                    LEFT JOIN ZMTMEDIAENCLOSURE m ON m.Z_PK = e.ZCURRENTMEDIAENCLOSURE
                    WHERE e.ZSTORETRACKID = ?
                ''', (int(episode_id),)).fetchone()
            finally:
                conn.close()
        except sqlite3.Error as e:
            print(f'Podcasts library not readable ({e}) — using the app\'s catalog answer...', file=sys.stderr)
        if row:
            pub_unix = (row[4] + 978307200) if row[4] else None
            pub_date = datetime.fromtimestamp(pub_unix, tz=timezone.utc).strftime('%Y-%m-%d') if pub_unix else ''
            # The description's HTML (paragraphs and lists kept), else its plain text; the episode's
            # artwork, else the show's ({w}x{h}bb.{f} filled in as a 600x600 JPEG)
            art = re.sub(r'\{w\}x\{h\}bb\.\{f\}$', '600x600bb.jpg', row[12] or '')
            return {
                'title':       row[0] or '',
                'author':      row[1] or '',
                'description': notes.description_md(row[11] or '') or row[2] or '',
                'duration':    row[3],
                'published':   pub_date,
                'guid':        row[5] or '',
                'show':        row[6] or '',
                'feed_url':    row[7] or '',
                'store_url':   row[8] or '',
                'season':      row[9],
                'episode':     row[10],
                'artwork_url': art if art.startswith('https://') and '{' not in art else '',
            }

    # 2. The catalog answer the app cached; 3. the app asked to show the episode
    entry = _catalog_details(episode_id)
    if entry is None and open_app and url and sys.platform == 'darwin':
        entry = details_in_app(url, episode_id)
    return _meta_from_catalog(entry) if entry else {}


def _meta_from_catalog(entry):
    """get_podcast_metadata's fields from a catalog answer's episode (its podcast included)."""
    a = entry.get('attributes') or {}
    show = next(iter((entry.get('relationships') or {}).get('podcast', {}).get('data') or []), {})
    sa = show.get('attributes') or {}
    ms = a.get('durationInMilliseconds')
    # The episode's artwork, else the show's (the library's template: 600x600 JPEG filled in)
    art = ((a.get('artwork') or {}).get('url') or (sa.get('artwork') or {}).get('url') or '')
    art = re.sub(r'\{w\}x\{h\}bb\.\{f\}$', '600x600bb.jpg', art)
    return {
        'title':       a.get('name') or a.get('itunesTitle') or '',
        'author':      a.get('artistName') or sa.get('artistName') or '',
        'description': notes.description_md(a.get('fullDescription') or '')
                       or (a.get('description') or {}).get('standard') or '',
        'duration':    int(ms / 1000) if ms else None,
        'published':   (a.get('releaseDateTime') or '')[:10],
        'guid':        a.get('guid') or '',
        'show':        sa.get('name') or '',
        'feed_url':    sa.get('feedUrl') or '',
        'store_url':   sa.get('url') or '',
        'season':      a.get('seasonNumber'),
        'episode':     a.get('episodeNumber'),
        'artwork_url': art if art.startswith('https://') and '{' not in art else '',
    }


def get_podcast_chapters(meta):
    """Fetch chapters and episode art for an episode.

    Returns (chapters, episode_img) where:
    - chapters is a list of {time, title, img?} dicts (img only present when available)
    - episode_img is the episode artwork URL string, or '' if not found

    Chapter sources (in priority order):
    1. ZMTCHAPTER in local SQLite (rare — usually empty)
    2. <podcast:chapters> JSON URL from RSS feed item
    """
    import sqlite3, struct

    # 1. Try ZMTCHAPTER in local DB
    db_path = os.path.join(PODCASTS_LIBRARY, 'Documents', 'MTLibrary.sqlite')
    if os.path.exists(db_path):
        try:
            conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
            c = conn.cursor()
            c.execute('SELECT Z_PK FROM ZMTEPISODE WHERE ZGUID = ?', (meta.get('guid', ''),))
            row = c.fetchone()
            if row:
                c.execute('SELECT ZTITLE, ZTIMEFRAMESDATA FROM ZMTCHAPTER WHERE ZEPISODE = ? ORDER BY Z_PK', (row[0],))
                db_chapters = []
                for title, time_data in c.fetchall():
                    if not title or not time_data:
                        continue
                    secs = None
                    try:
                        if len(time_data) >= 8:
                            secs = struct.unpack_from('<d', time_data)[0]
                        elif len(time_data) >= 4:
                            secs = struct.unpack_from('<f', time_data)[0]
                    except Exception:
                        pass
                    if secs is not None and secs >= 0:
                        db_chapters.append({'time': yt.fmt_tc(int(secs)), 'title': title})
                if db_chapters:
                    conn.close()
                    return db_chapters, ''
            conn.close()
        except Exception:
            pass

    # 2. Try <podcast:chapters> URL from RSS feed; also grab episode artwork
    feed_url = meta.get('feed_url', '')
    guid     = meta.get('guid', '')
    if not feed_url or not guid:
        return [], ''
    try:
        result = http.curl(feed_url)
        feed = result.stdout.decode('utf-8', errors='replace')
        items = re.split(r'<item[\s>]', feed, flags=re.IGNORECASE)
        chapters_url = ''
        episode_img  = ''
        for item in items:
            if guid in item:
                m = re.search(r'<podcast:chapters[^>]+url=["\']([^"\']+)["\']', item, re.IGNORECASE)
                if m:
                    chapters_url = m.group(1)
                img_m = re.search(r'<itunes:image[^>]+href=["\']([^"\']+)["\']', item, re.IGNORECASE)
                if img_m:
                    episode_img = img_m.group(1)
                break
        if not chapters_url:
            return [], episode_img
        result = http.curl(chapters_url)
        data = json.loads(result.stdout.decode('utf-8', errors='replace'))
        chapters = [
            {
                'time':  yt.fmt_tc(int(ch['startTime'])),
                'title': ch['title'],
                **({'img': ch['img']} if ch.get('img') else {}),
            }
            for ch in data.get('chapters', [])
            if ch.get('title') and ch.get('startTime') is not None
        ]
        return chapters, episode_img
    except Exception:
        return [], ''


def build_apple_podcast(url, project, created, ttml_path, meta=None):
    """Build an Obsidian note for an Apple Podcasts episode from a local TTML transcript.
    meta: the episode's get_podcast_metadata() result, when the caller already has it."""
    episode_id = apple_podcast_id(url)
    chunks     = parse_ttml(ttml_path)
    if meta is None:
        meta   = get_podcast_metadata(episode_id, url, open_app=False) if episode_id else {}

    title      = meta.get('title', '')
    show       = meta.get('show', '')
    author     = meta.get('author', '') or show
    desc       = yt.strip_timecode_lines(meta.get('description', ''))
    duration   = yt.fmt_tc(meta['duration']) if meta.get('duration') else ''
    published  = meta.get('published', '')
    store_url  = meta.get('store_url', '')
    season     = meta.get('season')
    episode    = meta.get('episode')
    # One 'episode' value: S02E08, or E08 when the show has no seasons
    episode    = ((f'S{int(season):02d}' if season else '') + (f'E{int(episode):02d}' if episode is not None else '')) or None

    words = sum(len(chunk['text'].split()) for chunk in chunks)

    # Build transcript with timed deep links: [**M:SS**](podcasts-url&t=N)
    transcript_lines = []
    for chunk in chunks:
        secs    = int(chunk['time'])
        tc      = yt.fmt_tc(secs)
        speaker = chunk['speaker']
        if store_url and episode_id:
            link = f'[**{tc}**]({store_url}?i={episode_id}&t={secs})'
        else:
            link = f'[**{tc}**]'
        speaker_label = re.sub(r'SPEAKER_(\d+)', r'Speaker \1', speaker)
        transcript_lines.append(f'{link} **{speaker_label}:** {chunk["text"]}')
    transcript_body = '\n\n'.join(transcript_lines)

    # Chapters: native (RSS podcast:chapters) → Gemini fallback
    native_chapters, episode_img = get_podcast_chapters(meta)
    if not episode_img:
        episode_img = meta.get('artwork_url', '')
    has_chapters    = bool(native_chapters)
    if has_chapters:
        transcript_body = yt.insert_chapters(transcript_body, native_chapters)

    # Gemini enrichment
    pod_content = f'Description:\n{desc}\n\nTranscript:\n{transcript_body}'
    ai_desc, ai_summary, ai_tags, ai_chapters = llm.ai_enrich(
        title, author, pod_content, needs_chapters=not has_chapters
    )

    if not has_chapters and ai_chapters:
        transcript_body = yt.insert_chapters(transcript_body, ai_chapters)
        has_chapters = True

    transcript_body = notes.link_safe_headings(transcript_body)
    contents = notes.build_index(transcript_body) or '[Chapters to be added]'
    contents_section = notes._toc_section(contents)

    # Frontmatter
    fm_description = ai_desc if ai_desc else '[Description to be added]'
    fm = notes.build_frontmatter(created, ai_tags, [
        notes.frontmatter_field('title',     title),
        f'description: {notes.yaml_str(fm_description)}',
        notes.frontmatter_url(url),
        notes.frontmatter_field('show',      show),
        notes.frontmatter_field('episode',   episode),
        notes.frontmatter_field('published', published),
        notes.frontmatter_field('site',      'Apple Podcasts'),
        notes.frontmatter_field('duration',  duration),
        notes.frontmatter_field('words',     words, quote=False) if words else None,
        notes.method_field('podcast'),
    ])
    summary = ai_summary if ai_summary else '[Summary to be added]'
    episode_art = f'\n![Episode art]({episode_img})\n' if episode_img else ''

    return f"""{fm}

---

# {notes.md_title(title)}

## Summary

{summary}

## Description
{episode_art}
{desc}

{contents_section}

## Transcript

{transcript_body}
"""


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
        time.sleep(0.25)


def _catalog_answer(episode_id, part=''):
    """The newest answer in Podcasts' web cache to the app's catalog lookup of the episode (an
    address with /podcast-episodes/<id>? and part in it), as JSON; or None."""
    import sqlite3
    db = os.path.join(PODCASTS_WEB_CACHE, 'Cache.db')
    if not os.path.exists(db):
        return None
    try:
        conn = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
        try:
            row = conn.execute(
                'SELECT d.isDataOnFS, d.receiver_data FROM cfurl_cache_response r '
                'JOIN cfurl_cache_receiver_data d ON d.entry_ID = r.entry_ID '
                'WHERE instr(r.request_key, ?) > 0 AND instr(r.request_key, ?) > 0 '
                'ORDER BY r.time_stamp DESC LIMIT 1',
                (f'/podcast-episodes/{episode_id}?', part)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    if not row:
        return None
    data = row[1] if isinstance(row[1], bytes) else str(row[1] or '').encode()
    if row[0]:
        try:
            with open(os.path.join(PODCASTS_WEB_CACHE, 'fsCachedData', os.path.basename(data.decode())), 'rb') as f:
                data = f.read()
        except OSError:
            return None
    try:
        answer = json.loads(data)
    except ValueError:
        return None
    return answer if isinstance(answer, dict) else None


def _catalog_gone(episode_id):
    """Whether Apple's catalog answered the app's lookup of the episode with 'not found' (a link to an
    episode that doesn't exist, or no longer does): its newest answer in the web cache."""
    answer = _catalog_answer(episode_id) or {}
    return any(e.get('status') == '404' for e in answer.get('errors') or [])


def _catalog_details(episode_id):
    """The episode in the catalog answer the app asked for to show its page (full description, the
    podcast with its feed), or None."""
    answer = _catalog_answer(episode_id, 'extend=fullDescription') or {}
    entry = next(iter(answer.get('data') or []), None)
    return entry if isinstance(entry, dict) and entry.get('attributes') else None


def _visit_in_app(url, episode_id, doing, work):
    """Open the episode in the Podcasts app in the background (macOS; the app launched hidden when it
    isn't running), run work(page, gone) on it, then put the app back as it was: quit when it wasn't
    running, else back on the user's page (Back pressed only over pages this opened, each checked) and
    hidden again when it was. A second try when the first is disturbed (the user clicked in the app).
    work returns (what it found or None, why not); the visit returns the same, why being 'gone' (no
    such episode) or 'failed' when the app can't be controlled."""
    state = _app('state', timeout=30)
    if state is None:
        return None, 'failed'
    running, hidden, front, start = (state.split('\n') + [''] * 4)[:4]
    running, hidden = running == 'true', hidden == 'true'
    print(f'Loading its {doing} in the Podcasts app, in the background...', file=sys.stderr, flush=True)
    link, found, why = re.sub(r'^https://', 'podcasts://', url), None, 'failed'
    for _ in range(2):
        page = _app('open', link)
        if not running or hidden:
            _app('hide')
        gone = _catalog_gone(episode_id)
        found, why = (None, 'gone') if gone else work(page if page != start else None)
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


def load_in_app(url, episode_id):
    """The episode's transcript, loaded by the Podcasts app in the background (macOS): its page
    scrolled to the Transcript link and the link pressed (see _visit_in_app). (the transcript's path
    or None, why not: 'gone' (no such episode), 'no link' (its page shows no transcript), 'failed')."""
    def press(page):
        pressed = _app('press') if page else None
        found = _wait_for_ttml(episode_id, APP_WAIT) if pressed == 'pressed' else None
        return found, 'no link' if pressed == 'no link' else 'failed'
    return _visit_in_app(url, episode_id, 'transcript', press)


def details_in_app(url, episode_id):
    """The episode's catalog details (see _catalog_details), fetched by the Podcasts app when it shows
    the episode in the background (see _visit_in_app); None when it can't."""
    def wait(page):
        end = time.time() + min(15, APP_WAIT)   # the app wrote it when its page showed; longer only when slow
        while page:
            if (entry := _catalog_details(episode_id)) or time.time() >= end:
                return entry, 'failed'
            time.sleep(0.25)
        return None, 'failed'
    return _visit_in_app(url, episode_id, 'details', wait)[0]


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
    if (program := compiled.program()) and (answer := compiled.call(
            program, 'podcast', waits=True, url=url, category=args.category, project=args.project,
            created=args.created, filename=args.filename, read_only=notes.read_only(args))):
        print(answer['stdout'], end='')   # defuddle-web: the same, in Rust
        return
    episode_id = apple_podcast_id(url)
    # the app is opened at most once: a visit for the transcript also caches the episode's details
    visited = bool(episode_id and sys.platform == 'darwin' and not find_podcast_ttml(episode_id))
    if visited and _get_transcript(url, episode_id) is False:
        return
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
    meta  = get_podcast_metadata(episode_id, url, open_app=not visited)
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

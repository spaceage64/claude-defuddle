#!/usr/bin/env python3
"""
Formats defuddle JSON output into an Obsidian vault note.
Reads defuddle JSON from stdin, writes formatted markdown to stdout.

Usage:
    defuddle parse "<url>" --json --md | python3 defuddle.py \
        --url "<url>" --project "<project>" --created "YYYY-MM-DD"
"""

import sys, json, re, argparse, bisect, subprocess, os, html, glob, shutil, shlex, tempfile, time, unicodedata, base64, difflib, gzip, random, plistlib, zipfile, inspect, collections
from urllib.parse import urlparse, urlunparse, quote, unquote, urljoin, urlencode
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

BROWSER_UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')

import io
import functools
import itertools
import threading
if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding='utf-8')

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

# ══════════════════════════════════════════════════════════════════════════════
#  SETTINGS
#  Change the values after the = sign. Text goes between quotes: 'like this'.
#  True / False switch a feature on or off.
# ══════════════════════════════════════════════════════════════════════════════

# ── 1. BASICS: most people only need these two ────────────────────────────────

# Where notes are saved: the folder of your Obsidian vault, or any other folder.
# Example: '/Users/you/Documents/Obsidian'. Leave '' for ~/Documents/Obsidian.
VAULT_PATH = ''

# Gemini key, for the summary, tags and file name of each note. It's free:
# get one at https://aistudio.google.com/apikey and paste it between the quotes.
# Without a key, Claude writes them instead (this uses your Claude usage).
GEMINI_API_KEY = ''

# ── 2. OPTIONAL FEATURES ──────────────────────────────────────────────────────

# Images: save the images of a page next to the note (in an img/ folder).
# False leaves them as links to the website.
ENABLE_IMAGES = True
# Make saved images smaller. Needs: brew install pngquant jpegoptim
ENABLE_IMAGE_COMPRESSION = True
# Shrink figures further (needs: brew install uv). Grey figures (scans, line
# art) and charts or diagrams in colour become PNGs with only a few colours.
# Photos are left alone.
GRAYSCALE_FIGURES = False
COLOR_FIGURES     = False
# Dark mode: add #invert to the embeds of black-ink figures (line art, plots, diagrams on white or
# transparent), and of flat-colour charts from PDFs, so Obsidian 1.16+ shows them light on dark
# (needs uv). Photos, screenshots and colour images from web pages are left alone.
INVERT_FIGURES = False

# PDFs (papers, books, PDF links)
KEEP_PDF = False                 # also save the original PDF next to the note
ENABLE_PDF_COMPRESSION = True    # make that saved PDF smaller (needs uv)
OCR_PDF = False                  # make scanned PDFs searchable (needs: brew install tesseract uv)
# How PDFs are turned into text:
#   'local_first'   — on your computer with marker (pipx install marker-pdf),
#                     or Datalab when marker isn't installed; when marker fails
#                     or loses part of the PDF, defuddle stops and says so
#                     instead of paying for Datalab
#   'datalab_first' — Datalab first, marker when Datalab fails
#   'local'         — marker only
#   'datalab'       — Datalab only
PDF_PROCESSOR = 'local_first'
# Datalab is an online PDF converter: about 10–15 cents per paper, and new
# accounts get $10 free. Key from https://datalab.to
DATALAB_API_KEY = ''

# Paywalled papers: the web address of a shadow library, e.g.
# 'https://science-library-example.box'. A paper that isn't free is opened there in
# your browser; save the PDF to your Downloads folder and defuddle continues.
# Leave '' to switch this off.
SHADOW_BASE_URL = ''
SHADOW_WAIT   = 600   # seconds to wait for that PDF (0 = keep waiting)
DOWNLOADS_DIR = ''    # your Downloads folder; '' finds it by itself

# Paywalled articles: the download link of the BPC Chrome master zip file, e.g.
# 'https://gitexample.ru/project/dev1234/bpc_uploads/blob/raw?file=bypass-chrome-clean-master.zip'.
# Its per-site rules (which browser name and referrer a site lets in) are tried
# before archives. The rules are downloaded again every BPC_UPDATE_DAYS days.
# '' switches it off.
BPC_SOURCE_URL  = ''
BPC_UPDATE_DAYS = 7

# Archives: copies of pages that can't be read directly (Wayback Machine,
# archive.is, Arquivo.pt, Common Crawl). With an Internet Archive key,
# defuddle can also make a new Wayback copy: 'access:secret' from
# https://archive.org/account/s3.php
INTERNET_ARCHIVE_API_KEY = ''

# Link types: False treats that kind of link as an ordinary web page.
ENABLE_YOUTUBE = True
ENABLE_PODCAST = True
ENABLE_PAPER   = True
ENABLE_PDF     = True   # links that point straight to a PDF

# ── 3. ADVANCED ───────────────────────────────────────────────────────────────

# AI provider for summaries, tags, chapters and file names:
#   'gemini' — Google Gemini (GEMINI_API_KEY above). '-latest' names always
#              use Google's newest model: gemini-flash-lite-latest,
#              gemini-flash-latest, gemini-pro-latest
#   'openai' — OpenAI, or any service that works like it: set AI_BASE_URL,
#              e.g. https://api.groq.com/openai/v1 ('' = OpenAI itself)
#   'ollama' — a local Ollama model (https://ollama.com), no key needed;
#              set AI_MODEL to a model you pulled, e.g. 'llama3.2'
# AI_MODEL can also be a list: the next one is tried when a model is busy or
# gone. AI_OLDER_MODELS: for a '-latest' name, also try this many older
# versions (they are often less busy).
AI_LLM          = 'gemini'
AI_MODEL        = 'gemini-flash-lite-latest'
AI_OLDER_MODELS = 2
AI_BASE_URL     = ''
OPENAI_API_KEY  = ''
# When the provider fails or has no key, Claude takes over with this model:
# 'haiku' (fast, cheap), 'sonnet' (better, slower), or '' for Claude's default.
AI_FALLBACK_MODEL = 'haiku'
# Most words the AI uses for a file name (papers add the author in front).
FILENAME_WORDS = 3

# Links are fetched looking exactly like your browser (needs uv), then like
# Chrome when a site refuses that. 'auto' = your default browser and its
# version; or one of 'safari', 'chrome', 'edge', 'brave', 'firefox'.
BROWSER = 'auto'

# macOS: when every step is refused, load the link in a hidden Safari window
# (scrolled through, so its images load too) and read it from Safari's cache,
# while you keep working; also for a page's images that can't be got. Needs
# Safari's Develop menu > Allow JavaScript from Apple Events. Off: the link
# opens in your browser, for you to load or save it.
SAFARI_LOAD = False

# A link that opens in your browser for you: seconds defuddle waits (0 = no
# limit) until you let it load there (Safari: read from its cache) or save it
# to your downloads folder, then it goes on by itself. Closing the tab (Safari,
# Chrome, Edge, Brave) tells it the page didn't load for you either: it stops
# waiting and goes on without it.
BROWSER_WAIT = 600

# Your name and email address, for sites that ask scripts to say who they are
# (the SEC only answers a user agent like 'Your Name you@example.com'); Crossref
# and OpenAlex answer faster with the email. Leave '' to keep them in KEYS_FILE
# (CONTACT_NAME=…, CONTACT_EMAIL=…) or the environment. Without an email that
# step is skipped.
CONTACT_NAME  = ''
CONTACT_EMAIL = ''

# Keeping keys out of this file: leave a key (or CONTACT_NAME, CONTACT_EMAIL)
# '' above and put it in a text file instead, one per line, like
# GEMINI_API_KEY=your-key. Set KEYS_FILE to that file. An environment variable
# with the same name also works.
KEYS_FILE = ''   # e.g. '~/.config/claude/keys.env'

# Speed and memory. PARALLEL_JOBS: links converted at the same time (shared by
# every defuddle run on this computer). FETCH_JOBS: links that start fetching
# at once, so every browser tab for a PDF opens at the start of a batch.
# IMAGE_JOBS: images downloaded at the same time. MIN_FREE_MEMORY: % of memory
# that must be free before a conversion starts (0 = don't check).
PARALLEL_JOBS   = 4
FETCH_JOBS      = 16
IMAGE_JOBS      = 6
MIN_FREE_MEMORY = 25

# marker (local PDF conversion). MARKER_PRECISE: False = quick (inline math can
# break); True = precise (slower; reads every page again and fixes the math);
# 'auto' = precise, except for PDFs that clearly contain no math.
# MARKER_NICE: CPU priority, 0 (normal) to 19 (lowest, other work goes first).
# MARKER_THREADS: CPU threads per run (0 = all performance cores).
# MARKER_TIMEOUT: hours before a run is stopped (0 = never: a long book at low
# priority can take more than 4 hours, and stopping it loses all of that work).
MARKER_PRECISE = False
MARKER_NICE    = 19
MARKER_THREADS = 4
MARKER_TIMEOUT = 4

# Archives: seconds to wait for a new Wayback copy, and how many of Common
# Crawl's newest monthly crawls to search (about 5 s each; 0 = off).
WAYBACK_SAVE_WAIT    = 120
COMMON_CRAWL_INDEXES = 2

# A fetch with fewer words than this counts as failed, and the next method is tried.
MIN_WORDS = 25
# PDF images that differ less than this (mean pixel difference, 0–255) from the
# one next to them count as the same image.
DUPLICATE_IMAGE_DIFF = 9
# ══════════════════════════════════════════════════════════════════════════════

SAVE_SUBFOLDER = 'defuddle'   # subfolder that notes are saved in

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


def curl(url, *options, max_time=15, text=False, follow=True, capture=True):
    """Run curl -s on url (following redirects unless follow=False) with extra curl options,
    stopped after max_time seconds. Returns the CompletedProcess: stdout as bytes, or str with text=True.
    --compressed decodes a gzip/deflate body (Wayback's id_ snapshots are served with
    Content-Encoding: gzip) and only asks for encodings this curl can decode. Without a user agent
    in options it says it's defuddle: the Wayback Machine answers curl's own (curl/8.x) with a 429."""
    if '-A' not in options and not any(re.match(r'user-agent:', o, re.I) for o in options):
        options = ('-A', CRAWLER_AGENT, *options)
    return subprocess.run(['curl', '-sL' if follow else '-s', '--compressed', '--max-time', str(max_time), *options, url],
                          capture_output=capture, text=text, timeout=max_time + 5)


def yaml_str(s):
    return '"' + str(s).replace('\\', '\\\\').replace('"', '\\"') + '"'


def md_title(title):
    """A page title as heading text: escape _ and * so Obsidian doesn't read them as emphasis."""
    return re.sub(r'(?<!\\)([_*])', r'\\\1', str(title))


def frontmatter_field(key, value, quote=True):
    if value is None or value == '':
        return None
    val = yaml_str(value) if quote else str(value)
    return f'{key}: {val}'


def frontmatter_url(*urls):
    """url is always a YAML list (one or more sources), so the property has one type vault-wide."""
    urls = [u for u in urls if u]
    return ('url:\n' + '\n'.join(f'  - {yaml_str(u)}' for u in urls)) if urls else None


# Frontmatter 'method' says where the content came from, not which internal fetch route was used
_METHOD_LABELS = {'native': 'web', 'native-md': 'web', 'native-page': 'web', 'browser': 'web', 'chrome': 'web',
                  'contact': 'web', 'google': 'web', 'saved': 'web', 'cache': 'web', 'safari': 'web',
                  'wayback': 'archive', 'archive-is': 'archive', 'common-crawl': 'archive', 'arquivo': 'archive'}


def method_field(method):
    """'method: defuddle-…' frontmatter line: web, archive, youtube, podcast, arxiv, marker or datalab."""
    return frontmatter_field('method', f'defuddle-{_METHOD_LABELS.get(method, method)}') if method else None


def _with_archive(d, archive_url):
    """Remember which archived copy the content came from (second 'url' value)."""
    return dict(d, archive_url=archive_url) if d else {}


def build_frontmatter(created, tags, extra_fields):
    """Build a YAML frontmatter block from common fields plus source-specific extras.

    extra_fields is a list of pre-formatted YAML lines (or None to skip).
    """
    fields = ['---'] + (['tags:'] + [f'  - {t}' for t in tags] if tags else [])
    if created:
        fields.append(f'created: {created}')
    for line in [x for x in extra_fields if x is not None]:
        fields.append(line)
    fields.append('---')
    return '\n'.join(fields)


_TRACKING_PARAM = re.compile(r'utm_\w+|fbclid|gclid|dclid|gbraid|wbraid|msclkid|yclid|twclid|igshid|'
                             r'mc_cid|mc_eid|_hsenc|_hsmi|mkt_tok|ref_src|ref_url|share_source|si', re.I)


def clean_url(url):
    """Strip the fragment and tracking parameters (utm_*, fbclid, ...) from a URL. Other query
    parameters stay: many pages are chosen by one (e.g. trader.aspx?id=symboldirdefs)."""
    p = urlparse(url)
    query = '&'.join(kv for kv in p.query.split('&') if kv and not _TRACKING_PARAM.fullmatch(kv.split('=', 1)[0]))
    return urlunparse((p.scheme, p.netloc, p.path, p.params, query, ''))


def is_youtube(url):
    return bool(re.match(r'^https?://(.*\.)?(youtube\.com|youtu\.be)/', url))


def youtube_id(url):
    m = re.search(r'(?:v=|youtu\.be/)([A-Za-z0-9_-]{11})', url)
    return m.group(1) if m else None


def fmt_tc(secs):
    """Format seconds as M:SS or H:MM:SS."""
    secs = int(secs)
    h, r = divmod(secs, 3600)
    m, s = divmod(r, 60)
    if h:
        return f'{h}:{str(m).zfill(2)}:{str(s).zfill(2)}'
    return f'{m}:{str(s).zfill(2)}'


def timecode_to_seconds(tc):
    parts = [int(p) for p in tc.split(':')]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def ttml_time_to_seconds(s):
    """Parse a TTML time expression to seconds (float).
    Handles plain floats ('51.640') and MM:SS.mmm / H:MM:SS.mmm formats."""
    if not s:
        return 0.0
    if ':' in s:
        parts = s.split(':')
        try:
            if len(parts) == 2:
                return float(parts[0]) * 60 + float(parts[1])
            return float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
        except ValueError:
            return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def strip_timecode_lines(text):
    """Remove lines that start or end with a timecode (chapter index entries in descriptions).
    Handles both YouTube style (MM:SS Title) and podcast style (Title [MM:SS])."""
    tc = r'\[?\d+:\d{2}(?::\d{2})?\]?'
    lines = [l for l in text.split('\n')
             if not re.match(rf'^\s*{tc}', l) and not re.search(rf'{tc}\s*$', l)]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()


def linkify_timecodes(text, vid_id):
    def replace(m):
        tc = m.group(1)
        secs = timecode_to_seconds(tc)
        return f'[**{tc}**](https://youtu.be/{vid_id}?t={secs})'
    return re.sub(r'^\*\*(\d+:\d{2}(?::\d{2})?)\*\*(?: ·)?', replace, text, flags=re.MULTILINE)


def extract_desc_tags(text):
    """Return list of lowercase hashtags found in text (without # prefix)."""
    return [t.lower().lstrip('#') for t in re.findall(r'#[a-zA-Z][a-zA-Z0-9_-]*', text)]


def remove_desc_tags(text):
    """Remove #hashtag tokens from text and clean up resulting blank lines."""
    text = re.sub(r'#[a-zA-Z][a-zA-Z0-9_-]*', '', text)
    # Collapse 3+ consecutive blank lines into 2
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


def insert_chapters(transcript_body, chapters):
    """Insert ### chapter headings into transcript at the correct timecode positions.
    Each chapter dict may include an optional 'img' URL, which is embedded below the heading."""
    if not chapters:
        return transcript_body

    # Parse and sort chapters by seconds; preserve full chapter dict
    chapter_list = sorted(
        [(timecode_to_seconds(ch['time']), ch) for ch in chapters]
    )

    tc_pattern = re.compile(r'^\[?\*\*(\d+:\d{2}(?::\d{2})?)\*\*\]')
    lines = transcript_body.split('\n')
    result = []
    ch_idx = 0

    def append_chapter(ch):
        result.append(f'### {ch["title"]}')
        if ch.get('img'):
            result.append('')
            result.append(f'![]({ch["img"]})')
        result.append('')

    for line in lines:
        m = tc_pattern.match(line)
        if m:
            line_secs = timecode_to_seconds(m.group(1))
            while ch_idx < len(chapter_list) and line_secs >= chapter_list[ch_idx][0]:
                append_chapter(chapter_list[ch_idx][1])
                ch_idx += 1
        result.append(line)

    # Append any remaining chapters (past the last timecode line)
    while ch_idx < len(chapter_list):
        result.append('')
        append_chapter(chapter_list[ch_idx][1])
        ch_idx += 1

    return '\n'.join(result)


def parse_vtt(content, vid_id, interval=30, breaks=()):
    """Parse VTT content into a transcript_body string with paragraph-level timestamps.

    Auto-detects rolling-window captions (take last line per cue) vs standalone
    captions (join all lines per cue). interval groups cues into ~N-second paragraphs;
    breaks (seconds, e.g. chapter starts) always begin a new paragraph.
    """
    raw_blocks = []
    for block in re.split(r'\n\n+', content):
        lines = block.strip().split('\n')
        time_line = None
        text_lines = []
        for line in lines:
            if re.match(r'[\d:.]+\s+-->\s+[\d:.]+', line):
                time_line = line.split('-->')[0].strip()
            elif line and not line.startswith('WEBVTT') and not line.startswith('Kind:') \
                    and not line.startswith('Language:'):
                clean = re.sub(r'<[^>]+>', '', line).strip()
                if clean:
                    text_lines.append(clean)
        if time_line and text_lines:
            parts = time_line.split(':')
            try:
                secs = (float(parts[0])*3600 + float(parts[1])*60 + float(parts[2])
                        if len(parts) == 3 else float(parts[0])*60 + float(parts[1]))
            except (ValueError, IndexError):
                continue
            raw_blocks.append((secs, text_lines))

    if not raw_blocks:
        return ''

    # Auto-detect rolling window: if lines from one cue appear in the next, it's rolling
    sample = raw_blocks[:min(len(raw_blocks), 10)]
    overlaps = sum(
        1 for i in range(1, len(sample))
        if any(line in sample[i][1] for line in sample[i-1][1])
    )
    rolling = len(sample) >= 3 and overlaps >= 2

    # Convert raw blocks to (secs, text)
    if rolling:
        blocks = [(s, tl[-1]) for s, tl in raw_blocks]   # last line = new content
    else:
        blocks = [(s, ' '.join(tl)) for s, tl in raw_blocks]  # join all lines

    if not blocks:
        return ''

    # Deduplicate (handles auto-caption rolling window repeats; harmless for manual)
    deduped = [blocks[0]]
    for b in blocks[1:]:
        if b[1] != deduped[-1][1]:
            deduped.append(b)

    # Group cues into paragraphs of ~interval seconds
    paragraphs = []
    group_start = None
    group_texts = []
    for secs, text in deduped:
        if group_start is None:
            group_start = secs
            group_texts = [text]
        # Chapter starts are whole seconds and a line often starts a split second early: round
        elif secs - group_start >= interval or any(group_start < b <= round(secs) for b in breaks):
            paragraphs.append((group_start, ' '.join(group_texts)))
            group_start = secs
            group_texts = [text]
        else:
            group_texts.append(text)
    if group_texts:
        paragraphs.append((group_start, ' '.join(group_texts)))

    out = []
    for secs, text in paragraphs:
        text = html.unescape(text)
        text = re.sub(r'\s*>>\s*', '\n', text).strip()
        tc = fmt_tc(round(secs))
        link = f'[**{tc}**](https://youtu.be/{vid_id}?t={round(secs)})'
        out.append(f'{link} {text}')

    return '\n\n'.join(out)


def yt_info(url):
    """Fetch video metadata (title, channel, description, duration, chapters, ...) from yt-dlp.
    Returns the yt-dlp info dict, or {} on failure."""
    try:
        result = subprocess.run(
            ['yt-dlp', '--skip-download', '--dump-single-json', url],
            capture_output=True, text=True, timeout=30
        )
        return json.loads(result.stdout)
    except Exception:
        return {}


def fetch_youtube(url):
    """Defuddle's parse of a YouTube page, with title/channel/date filled in from yt-dlp when
    defuddle returns nothing. Returns {} if neither could read the video."""
    d = fetch_defuddle(url)
    if not d.get('title'):
        info = yt_info(url)
        if info.get('title'):
            date = info.get('upload_date') or ''
            d = dict(d, title=info['title'], site='YouTube',
                     author=info.get('channel') or info.get('uploader', ''),
                     published=f'{date[:4]}-{date[4:6]}-{date[6:8]}' if len(date) == 8 else '')
    return d if d.get('title') else {}


NO_SUBTITLES = '*No subtitles available for this video.*'


def yt_duration(info):
    """Video length as M:SS or H:MM:SS, like the transcript timecodes."""
    return fmt_tc(info['duration']) if info.get('duration') else info.get('duration_string', '')


def youtube_transcript(content, url, vid_id, yt_chapters):
    """Transcript for a video: yt-dlp captions (with yt-dlp's chapters), else defuddle's own
    transcript. Returns (transcript_body, has_chapters); the body is '' if the video has no subtitles."""
    # Paragraphs break at chapter starts, so every chapter heading lands right before its own text
    breaks = [ch['start_time'] for ch in yt_chapters]
    vtt_transcript = fetch_vtt(url, vid_id, breaks) if vid_id else None
    if vtt_transcript:
        if not yt_chapters:
            return vtt_transcript, False  # Let Gemini generate chapters
        # Use accurate chapter timestamps from yt-dlp
        chapter_list = [{'time': fmt_tc(int(ch['start_time'])),
                         'title': 'Introduction' if re.match(r'^<Untitled Chapter', ch['title']) else ch['title']}
                        for ch in yt_chapters]
        return insert_chapters(vtt_transcript, chapter_list), True

    # Fall back to defuddle's transcript; without one its content is only the embed and description
    m = re.search(r'^## Transcript[ \t]*$', content, re.MULTILINE)
    if not m:
        return '', False
    transcript_body = content[m.end():].strip()
    if vid_id:
        transcript_body = linkify_timecodes(transcript_body, vid_id)
    return transcript_body, bool(re.search(r'^### ', transcript_body, re.MULTILINE))


def present_youtube(d, url):
    """Read-only output for a video: title, channel, duration, description and transcript."""
    info      = yt_info(url)
    title     = strip_title_suffix(d.get('title', ''))
    meta_line = ' · '.join(x for x in (d.get('author', ''), yt_duration(info)) if x)
    desc      = strip_timecode_lines(info.get('description') or d.get('description', ''))
    transcript_body, _ = youtube_transcript(d.get('content', ''), url, youtube_id(url),
                                            info.get('chapters') or [])
    if not transcript_body:
        print('No subtitles available for this video — showing its title and description only.',
              file=sys.stderr)
    parts = [f'# {md_title(title)}', meta_line, '## Description', desc.strip(),
             '## Transcript', transcript_body or NO_SUBTITLES]
    print('\n\n'.join(p for p in parts if p))


def fetch_vtt(url, vid_id, breaks=()):
    """Fetch VTT transcript via yt-dlp, preferring manual captions over auto-generated.
    Returns parsed transcript_body string or None."""
    vtt_path = f'/tmp/yt_{vid_id}.en.vtt'
    try:
        # Try manual captions first (better quality)
        subprocess.run(
            ['yt-dlp', '--write-sub', '--skip-download', '--sub-format', 'vtt',
             '--sub-langs', 'en', '-o', f'/tmp/yt_{vid_id}', url],
            capture_output=True, text=True, timeout=60
        )
        if os.path.exists(vtt_path):
            content = open(vtt_path).read()
            result = parse_vtt(content, vid_id, breaks=breaks)
            if result.strip():
                return result

        # Fall back to auto-generated captions
        subprocess.run(
            ['yt-dlp', '--write-auto-sub', '--skip-download', '--sub-format', 'vtt',
             '--sub-langs', 'en', '-o', f'/tmp/yt_{vid_id}', url],
            capture_output=True, text=True, timeout=60
        )
        if os.path.exists(vtt_path):
            content = open(vtt_path).read()
            result = parse_vtt(content, vid_id, breaks=breaks)
            if result.strip():
                return result

        return None
    except Exception:
        return None
    finally:
        for f in glob.glob(f'/tmp/yt_{vid_id}.*'):
            try:
                os.unlink(f)
            except Exception:
                pass


def download_youtube(url, save_dir, filename_base, video_quality=None, audio_quality=None):
    """Download a YouTube video (or just its audio/video track) next to the note.

    video_quality: max height in pixels (e.g. 720); None = highest; 0 = audio only.
    audio_quality: max audio bitrate in kbps (e.g. 64); None = highest; 0 = video only (no sound).
    Video (with or without sound) → vid/{filename_base}-NNN.mp4; audio only → aud/{filename_base}-NNN.m4a.
    H.264 + AAC are preferred at the chosen resolution for playback in Obsidian on iOS;
    if YouTube has no H.264 at that resolution, another codec (VP9/AV1) is used and a
    warning with a ready-made ffmpeg conversion command is printed.
    English subtitles (manual, else auto-generated), chapters, metadata and the
    thumbnail are embedded in the file. Returns the path relative to save_dir, or None.
    """
    audio_only = video_quality == 0
    no_audio   = audio_quality == 0
    sub, ext   = ('aud', 'm4a') if audio_only else ('vid', 'mp4')
    out_dir = os.path.join(save_dir, sub)
    os.makedirs(out_dir, exist_ok=True)
    # Continue numbering after the highest existing file for this note
    nums = [int(m.group(1)) for f in os.listdir(out_dir)
            if (m := re.match(rf'^{re.escape(filename_base)}-(\d{{3}})\.', f))]
    name = f'{filename_base}-{max(nums, default=0) + 1:03d}'
    out_path = os.path.join(out_dir, f'{name}.{ext}')

    sort = []
    if not audio_only:
        sort += [f'res:{video_quality}' if video_quality else 'res', 'vcodec:h264']
    if not no_audio:
        sort += ['acodec:aac'] + ([f'abr:{audio_quality}'] if audio_quality else [])
    if audio_only:
        # m4a can't take yt-dlp's --embed-subs, so subs are written as .srt and muxed in below
        fmt = ['-f', 'ba/b', '-x', '--audio-format', 'm4a', '--convert-subs', 'srt']
    else:
        fmt = ['-f', 'bv*' if no_audio else 'bv*+ba/b',
               '--merge-output-format', 'mp4', '--remux-video', 'mp4', '--embed-subs']
    cmd = ['yt-dlp', *fmt, '-S', ','.join(sort),
           '--write-subs', '--write-auto-subs', '--sub-langs', 'en',
           '--embed-chapters', '--embed-metadata', '--embed-thumbnail',
           '--quiet', '--no-warnings', '-o', os.path.join(out_dir, f'{name}.%(ext)s'), url]
    # YouTube occasionally returns HTTP 403 on a fragment — one retry usually fixes it
    for attempt in range(2):
        r = subprocess.run(cmd, stdout=sys.stderr, stderr=sys.stderr)
        if r.returncode == 0 and os.path.exists(out_path):
            break
        print(f'Download failed (attempt {attempt + 1}/2).', file=sys.stderr)

    srt = os.path.join(out_dir, f'{name}.en.srt')
    if audio_only and os.path.exists(out_path) and os.path.exists(srt):
        tmp = os.path.join(out_dir, f'{name}.tmp.m4a')
        r = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', out_path, '-i', srt,
                            '-map', '0', '-map', '1', '-dn', '-c', 'copy', '-c:s', 'mov_text',
                            '-metadata:s:s:0', 'language=eng', tmp],
                           capture_output=True, text=True)
        if r.returncode == 0:
            os.replace(tmp, out_path)
        else:
            print('WARNING: could not embed subtitles in the audio file.', file=sys.stderr)

    # Remove leftover sidecar files (subs/thumbnail/temp) from the run
    for f in glob.glob(os.path.join(out_dir, f'{name}.*')):
        if f != out_path:
            os.unlink(f)
    if not os.path.exists(out_path):
        if not os.listdir(out_dir):
            os.rmdir(out_dir)
        return None

    if not audio_only:
        try:
            codec, height = subprocess.run(
                ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=codec_name,height',
                 '-of', 'csv=p=0', out_path], capture_output=True, text=True, timeout=30).stdout.strip().split(',')
            if codec != 'h264':
                # H.264 is the safest choice up to 1080p; above that H.265 keeps files much smaller.
                # hvc1/avc1 tags are needed for Apple playback. -dn drops yt-dlp's chapter data track
                # (chapters themselves are kept), -map 0 keeps subs and cover art.
                enc = (['libx264', '-crf', '23', '-preset', 'slow', '-tag:v:0', 'avc1'] if int(height) < 1080
                       else ['libx265', '-crf', '26', '-preset', 'medium', '-tag:v:0', 'hvc1'])
                tmp = out_path[:-4] + '.conv.mp4'
                conv = ' '.join(shlex.quote(a) for a in
                                ['ffmpeg', '-i', out_path, '-map', '0', '-dn', '-c', 'copy', '-c:v:0', *enc,
                                 '-movflags', '+faststart', tmp])
                print(f'WARNING: no H.264 at {height}p — saved as {codec}, which may not play in Obsidian on iPhone.\n'
                      f'Convert to {"H.264" if int(height) < 1080 else "H.265"} '
                      f'(keeps subtitles, chapters, metadata and cover art):\n'
                      f'  {conv} && mv {shlex.quote(tmp)} {shlex.quote(out_path)}', file=sys.stderr)
        except Exception:
            pass
    return f'{sub}/{name}.{ext}'


# Gemini 4 models are named after elements instead of their family: the family each one replaces
GEMINI_ELEMENTS = {'hydrogen': 'flash'}


def older_gemini_models(alias, newest=False):
    """Older stable versions of a Gemini '-latest' alias's family, newest first, from Gemini's model
    list (e.g. gemini-flash-lite-latest → gemini-3.1-flash-lite, gemini-2.5-flash-lite); element-named
    models (gemini-4-hydrogen) count for the family in GEMINI_ELEMENTS. The newest version is left out:
    that is the one the alias points at, unless newest (the alias itself is gone, HTTP 404).
    [] for other names or when the list fails."""
    family = re.fullmatch(r'gemini-(.+)-latest', alias)
    if not family:
        return []
    try:
        r = curl(f'https://generativelanguage.googleapis.com/v1beta/models?key={AI_API_KEY}&pageSize=1000', max_time=10)
        listed = json.loads(r.stdout).get('models', [])
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    versions = []
    for m in listed:
        v = re.fullmatch(r'models/(gemini-(\d+(?:\.\d+)*)-([a-z-]+))', m.get('name', ''))
        if v and GEMINI_ELEMENTS.get(v.group(3), v.group(3)) == family.group(1) \
                and 'generateContent' in m.get('supportedGenerationMethods', []):
            versions.append((tuple(map(int, v.group(2).split('.'))), v.group(1)))
    return [name for _, name in sorted(versions, reverse=True)[0 if newest else 1:]]


_ai_last_model = None   # the model that last answered ai_request, for available_ai_model()


def ai_request(prompt, timeout=60, json_reply=False, image=None):
    """Send a prompt to the provider configured by AI_LLM / AI_MODEL and return the reply text.
    image: (mime type, bytes) sent along with the prompt (a page of a PDF, for example).
    With a list of models, an overloaded, rate-limited or retired one (HTTP 404/429/5xx, timeout) passes
    to the next, and then to AI_OLDER_MODELS older versions of a Gemini '-latest' alias (with the newest
    version itself when the alias is gone). json_reply asks the
    provider for valid JSON only. Raises when all fail; callers then fall back to the Claude CLI."""
    global _ai_last_model
    import urllib.request as _urlreq, urllib.error as _urlerr
    models = [AI_MODEL] if isinstance(AI_MODEL, str) else list(AI_MODEL)
    older = AI_LLM == 'gemini' and AI_OLDER_MODELS > 0   # older versions not added yet
    mime, data = (image[0], base64.b64encode(image[1]).decode()) if image else ('', '')
    i = 0
    while i < len(models):
        model = models[i]
        last = i == len(models) - 1 and not older
        if AI_LLM == 'gemini':
            url  = f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={AI_API_KEY}'
            body = {'contents': [{'parts': [{'text': prompt}] + ([{'inline_data': {'mime_type': mime, 'data': data}}] if image else [])}],
                    **({'generationConfig': {'responseMimeType': 'application/json'}} if json_reply else {})}
            headers, pick = {}, lambda d: d['candidates'][0]['content']['parts'][0]['text']
        elif AI_LLM == 'openai':
            url  = (AI_BASE_URL.rstrip('/') + '/chat/completions') if AI_BASE_URL else 'https://api.openai.com/v1/chat/completions'
            content = [{'type': 'text', 'text': prompt}, {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{data}'}}] if image else prompt
            body = {'model': model, 'messages': [{'role': 'user', 'content': content}],
                    **({'response_format': {'type': 'json_object'}} if json_reply else {})}
            headers, pick = {'Authorization': f'Bearer {AI_API_KEY}'}, lambda d: d['choices'][0]['message']['content']
        elif AI_LLM == 'ollama':
            url  = 'http://localhost:11434/api/generate'
            body = {'model': model, 'prompt': prompt, 'stream': False, **({'format': 'json'} if json_reply else {}),
                    **({'images': [data]} if image else {})}
            headers, pick = {}, lambda d: d['response']
        else:
            raise ValueError(f'Unsupported AI_LLM: {AI_LLM!r}')
        req = _urlreq.Request(url, data=json.dumps(body).encode(),
                              headers={'Content-Type': 'application/json', **headers})
        try:
            # An overloaded model can hang instead of answering 503: don't wait long when another follows
            with _urlreq.urlopen(req, timeout=timeout if last else min(timeout, 20)) as r:
                reply = pick(json.loads(r.read()))
            _ai_last_model = model
            return reply
        except (_urlerr.HTTPError, TimeoutError, _urlerr.URLError) as e:
            gone = getattr(e, 'code', 0) == 404   # model retired or renamed
            busy = gone or isinstance(e, TimeoutError) or getattr(e, 'code', 0) in (429, 500, 502, 503, 504) \
                   or isinstance(getattr(e, 'reason', None), TimeoutError)
            if busy and older and i == len(models) - 1:
                older = False
                retired = gone and model == models[0]
                models += [m for m in older_gemini_models(models[0], newest=retired)
                           if m not in models][:AI_OLDER_MODELS + retired]
            if not busy or i == len(models) - 1:
                raise
            print(f'{model} unavailable ({e}) — trying {models[i + 1]}...', file=sys.stderr)
        i += 1


def available_ai_model():
    """The first model in the AI_MODEL fallback chain that answers right now, for tools that take one
    model name (marker); the first configured model when none answers."""
    try:
        ai_request('Reply with OK.', timeout=30)
        return _ai_last_model
    except Exception:
        return AI_MODEL if isinstance(AI_MODEL, str) else AI_MODEL[0]


def ai_enrich(title, author, content, needs_chapters=False):
    """Call an AI model for description, summary, tags, and optionally chapters.

    Uses the provider configured by AI_LLM / AI_MODEL via direct API call.
    Falls back to the Claude CLI (always available in Claude Code) if the call fails.
    """
    if not content or len(content.split()) < MIN_WORDS:
        return '', '', [], []

    chapters_field = ''
    chapters_rule  = ''
    if needs_chapters:
        chapters_field = ',\n  "chapters": [{"time": "M:SS or H:MM:SS", "title": "..."}, ...]'
        chapters_rule  = '- chapters: list of logical sections with their start timecode from the transcript (5-10 chapters)\n'

    prompt = f"""Analyze this content and return ONLY a valid JSON object with exactly these fields:
{{
  "description": "a clear, neutral description in ~25 words",
  "summary": "a summary of the key points in ~110 words",
  "tags": ["lowercase-kebab-case-tag", ...]{chapters_field}
}}

Rules:
- tags: 5-10 items, lowercase kebab-case, about the content (e.g. "obsidian", "note-taking")
{chapters_rule}- Return ONLY the JSON object, no other text, no markdown code fences

Title: {title}
Author: {author}

Content:
{content}"""

    def _parse(raw):
        raw = re.sub(r'^```(?:json)?\s*', '', raw.strip())
        raw = re.sub(r'\s*```$', '', raw)
        data = json.loads(raw)
        return (
            data.get('description', ''),
            data.get('summary', ''),
            # Not every model keeps to kebab case (gemini-2.5-flash-lite: 'database systems', 'MonetDB')
            list(dict.fromkeys(t for t in (_slug(t) for t in data.get('tags', [])) if t)),
            data.get('chapters', [])
        )

    # Try configured provider via direct API call
    if AI_API_KEY or AI_LLM == 'ollama':
        try:
            return _parse(ai_request(prompt, json_reply=True))
        except Exception as e:
            print(f'{AI_LLM} enrichment failed ({e}) — falling back to Claude...', file=sys.stderr)

    # Fall back to Claude CLI (always available in Claude Code, no key needed)
    try:
        result = subprocess.run(
            ['claude', '-p', prompt, '--model', AI_FALLBACK_MODEL, '--output-format', 'text'] if AI_FALLBACK_MODEL else ['claude', '-p', prompt, '--output-format', 'text'],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120
        )
        return _parse(result.stdout)
    except Exception as e:
        print(f'Claude enrichment failed too ({e}) — no description, summary or tags.', file=sys.stderr)
        return '', '', [], []


_TEX_SYMBOLS = {
    'geq': '≥', 'ge': '≥', 'leq': '≤', 'le': '≤', 'neq': '≠', 'ne': '≠', 'approx': '≈', 'sim': '~',
    'times': '×', 'cdot': '·', 'pm': '±', 'infty': '∞', 'to': '→', 'rightarrow': '→', 'leftarrow': '←',
    'in': '∈', 'notin': '∉', 'subset': '⊂', 'subseteq': '⊆', 'cup': '∪', 'cap': '∩', 'partial': '∂',
    'nabla': '∇', 'sum': 'Σ', 'prod': 'Π', 'int': '∫', 'sqrt': '√', 'ell': 'ℓ',
    'alpha': 'α', 'beta': 'β', 'gamma': 'γ', 'delta': 'δ', 'epsilon': 'ε', 'varepsilon': 'ε', 'zeta': 'ζ',
    'eta': 'η', 'theta': 'θ', 'vartheta': 'ϑ', 'iota': 'ι', 'kappa': 'κ', 'lambda': 'λ', 'mu': 'μ', 'nu': 'ν',
    'xi': 'ξ', 'pi': 'π', 'rho': 'ρ', 'sigma': 'σ', 'tau': 'τ', 'upsilon': 'υ', 'phi': 'φ', 'varphi': 'φ',
    'chi': 'χ', 'psi': 'ψ', 'omega': 'ω', 'Gamma': 'Γ', 'Delta': 'Δ', 'Theta': 'Θ', 'Lambda': 'Λ', 'Xi': 'Ξ',
    'Pi': 'Π', 'Sigma': 'Σ', 'Phi': 'Φ', 'Psi': 'Ψ', 'Omega': 'Ω',
}


def _heading_display(title):
    """Return a plain-text display string for a heading that may contain LaTeX or markdown.

    Used to produce readable [[#anchor|display]] wikilinks for math headings.
    Strips paired bold/italic markers (**text** and *text*, no spaces inside),
    LaTeX commands, and $...$ math wrappers.
    """
    s = title
    # Strip paired **bold** markers (no space between ** and text)
    s = re.sub(r'\*\*(\S[^*]*\S|\S)\*\*', r'\1', s)
    # Strip paired *italic* markers (no space between * and text)
    s = re.sub(r'\*(\S[^*]*\S|\S)\*', r'\1', s)
    # \operatorname{name} → name (with trailing space to separate from next token)
    s = re.sub(r'\\operatorname\{([^}]+)\}', r'\1 ', s)
    # \mathcal{X}, \mathbb{X}, \mathrm{X} etc. → X
    s = re.sub(r'\\math\w+\{([^}]+)\}', r'\1', s)
    # \mathcal X (no braces, single letter) → X
    s = re.sub(r'\\math\w+\s+([A-Za-z])', r'\1', s)
    # Strip $...$ wrappers (keep inner content)
    s = re.sub(r'\$([^$]+)\$', r'\1', s)
    # Accents keep their letter (\widehat{SR} → SR), escaped braces become braces
    s = re.sub(r'\\(?:widehat|hat|widetilde|tilde|bar|overline|underline|vec|dot|ddot|boldsymbol|bm)\{([^{}]*)\}',
               r'\1', s)
    s = s.replace(r'\{', '{').replace(r'\}', '}')
    # Symbols as their Unicode character ($k \geq 1$ → k ≥ 1), Greek letters too
    s = re.sub(r'\\([a-zA-Z]+)\b', lambda m: _TEX_SYMBOLS.get(m.group(1), m.group(0)), s)
    # Strip remaining \commands (leave their arguments in place)
    s = re.sub(r'\\[a-zA-Z]+', '', s)
    # Collapse multiple spaces
    s = re.sub(r'  +', ' ', s).strip()
    return s


_SUP_SYMBOLS = {'TM': '™', 'tm': '™', '™': '™', 'R': '®', '®': '®', 'SM': '℠', 'sm': '℠',
                '2122': '™', '00ae': '®', '00AE': '®', '2120': '℠'}   # also as Unicode codes (broken pages)
_SUPERSCRIPT = str.maketrans('0123456789+-=()n', '⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ')


def sup_symbols(text):
    """<sup>TM</sup> → ™, <sup>R</sup> → ®, <sup>SM</sup> → ℠ (marker writes superscripts as HTML)."""
    return re.sub(r'<sup>\s*(' + '|'.join(_SUP_SYMBOLS) + r')\s*</sup>', lambda m: _SUP_SYMBOLS[m.group(1)], text)


def clean_heading_text(text):
    """A title or heading as plain text for links and frontmatter: ™/®/℠ as symbols, a footnote marker at
    the end removed (…returns<sup>1</sup>), other superscripts as Unicode (R<sup>2</sup> → R²) or plain
    text, '|' as ' / ' (it breaks [[#heading]] links), no trailing spaces."""
    text = sup_symbols(text)
    text = re.sub(r'\s*<sup>[^<]{1,4}</sup>\s*$', '', text)
    text = re.sub(r'(?<=[\w.)?!])\s*(?:(?:\\\*){1,3}|[†‡§]{1,3})\s*$', '', text)   # …UNCERTAINTY\* (footnote marker)
    text = re.sub(r'<sup>([^<]*)</sup>',
                  lambda m: m.group(1).translate(_SUPERSCRIPT) if re.fullmatch(r'[0-9+\-=()n]+', m.group(1))
                  else m.group(1), text)
    # Crossref titles can be wrapped XML: '1/\n      <i>N</i>\n      Portfolio' is '1/N Portfolio'
    text = re.sub(r'(?<=[/(\[-])\s*\n\s*', '', text)
    text = re.sub(r'</?(?:sub|sup|em|strong|i|b|span)\b[^>]*>', '', text)
    text = re.sub(r'(\*\*|__)(.+?)\1', r'\2', text)      # **bold** (marker bolds titles): no markup in frontmatter
    text = re.sub(r'\s+', ' ', text)
    return re.sub(r'\s*\|\s*', ' / ', text).strip()


def link_safe_headings(content):
    """Headings that links can point to, cleaned by clean_heading_text()."""
    return re.sub(r'^(#{1,6} )(.*)$', lambda m: m.group(1) + clean_heading_text(m.group(2)), content, flags=re.M)


def build_index(content, min_level=2):
    """Build a nested index from markdown headings: each heading sits one step (2 spaces) below the
    nearest heading above it with a lower level. Steps of one keep it a nested list; a bigger jump
    (e.g. ## straight to ####) would render as a code block in CommonMark/Obsidian."""
    # Outside code blocks: '# comment' lines in code are not headings
    prose = re.sub(r'^(```|~~~).*?^\1[^\n]*$', '', content, flags=re.MULTILINE | re.DOTALL)
    headings = re.findall(r'^(#{' + str(min_level) + r',6})\s+(.+)$', prose, re.MULTILINE)
    if not headings:
        return None
    repeated = {t for t in (t for _, t in headings) if sum(1 for _, x in headings if x == t) > 1}
    lines, parents = [], []   # (level, title) of the headings the current one is nested in
    for hashes, title in headings:
        while parents and parents[-1][0] >= len(hashes):
            parents.pop()
        indent = '  ' * len(parents)
        # A repeated title ('Exercises' in every chapter) links through its parent: [[#2 Data#Exercises]]
        path = f'{parents[-1][1]}#{title}' if title in repeated and parents else title
        parents.append((len(hashes), title))
        display = _heading_display(title)
        if display != path:
            lines.append(f'{indent}- [[#{path}|{display}]]')
        else:
            lines.append(f'{indent}- [[#{path}]]')
    return '\n'.join(lines)


def _toc_section(toc, heading='Contents'):
    """Wrap a TOC block in a collapsed callout with a trailing divider, for consistent note structure."""
    body = '\n'.join(f'> {line}' if line.strip() else '>' for line in toc.splitlines())
    return f'> [!note]- {heading}\n{body}\n\n---'


def strip_title_suffix(title):
    """Strip trailing site-name suffix when title has 3+ parts (e.g. 'Page - Section - Site').
    Two-part titles like 'Commands - Developer Documentation' are kept as-is."""
    if not title:
        return title
    parts = re.split(r'\s+[-—|]\s+', title)
    if len(parts) >= 3:
        return re.sub(r'\s+[-—|]\s+[^-—|]+$', '', title).strip()
    return title


def _dedup_note_tags(note):
    """Remove duplicate tags from a note's YAML frontmatter (case-insensitive, order preserved)."""
    m = re.search(r'(tags:\n)((?:  - [^\n]+\n)+)', note)
    if not m:
        return note
    seen = set()
    deduped = []
    for line in m.group(2).splitlines():
        key = line.strip().removeprefix('- ').lower()
        if key not in seen:
            seen.add(key)
            deduped.append(line)
    return note[:m.start()] + m.group(1) + '\n'.join(deduped) + '\n' + note[m.end():]


def build_youtube(d, url, project, created):
    title     = strip_title_suffix(d.get('title', ''))
    author    = d.get('author', '')
    published = (d.get('published') or '')[:10]
    site      = d.get('site', 'YouTube')
    words     = d.get('wordCount')
    content   = d.get('content', '')

    vid_id    = youtube_id(url)
    short_url = f'https://youtu.be/{vid_id}' if vid_id else url

    info     = yt_info(url)
    duration = yt_duration(info)
    desc     = strip_timecode_lines(info.get('description') or d.get('description', ''))

    # VTT captions give granular per-sentence timestamps; defuddle's transcript is the fallback
    transcript_body, has_chapters = youtube_transcript(content, url, vid_id, info.get('chapters') or [])

    # Gemini enrichment
    yt_content = f"Description:\n{desc}\n\nTranscript:\n{transcript_body}"
    ai_desc, ai_summary, ai_tags, ai_chapters = ai_enrich(
        title, author, yt_content, needs_chapters=bool(transcript_body) and not has_chapters
    )

    # Insert AI-generated chapters if needed
    if not has_chapters and ai_chapters:
        transcript_body = insert_chapters(transcript_body, ai_chapters)
        has_chapters = True

    # Collect and deduplicate tags (no # prefix — Obsidian adds it in display)
    desc_tags = extract_desc_tags(desc)
    all_tags = list(dict.fromkeys(desc_tags + ai_tags))

    # Remove hashtags from description text
    desc = remove_desc_tags(desc)
    # Remove standalone TOC header lines (e.g. "Chapters", "Timestamps") — we build our own index
    desc = re.sub(r'(?im)^(index|contents|chapters|toc|timestamps)\s*$\n?', '', desc)
    # Strip all blank lines — Obsidian renders line spacing natively
    desc = '\n'.join(line for line in desc.splitlines() if line.strip())

    # Build Contents from chapter headings (none without a transcript)
    transcript_body = link_safe_headings(transcript_body)
    contents = build_index(transcript_body) or '[Chapters to be added]'
    contents_section = _toc_section(contents) + '\n\n' if transcript_body else ''

    fm_description = ai_desc if ai_desc else '[Description to be added]'
    fm = build_frontmatter(created, all_tags, [
        frontmatter_field('title', title),
        f'description: {yaml_str(fm_description)}',
        frontmatter_url(short_url),
        frontmatter_field('channel', author),
        frontmatter_field('published', published),
        frontmatter_field('site', site),
        frontmatter_field('duration', duration),
        frontmatter_field('words', words, quote=False) if words else None,
        method_field('youtube'),
    ])
    summary = ai_summary if ai_summary else '[Summary to be added]'

    return f"""{fm}

---

# {md_title(title)}

## Summary

{summary}

## Description

![]({short_url})

{desc}

{contents_section}## Transcript

{transcript_body or NO_SUBTITLES}
"""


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


def find_podcast_ttml(episode_id):
    """Find the local TTML transcript file for an episode by its ID."""
    pattern = os.path.join(PODCASTS_LIBRARY, '**', f'*{episode_id}*.ttml')
    files = glob.glob(pattern, recursive=True)
    return files[0] if files else None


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

    # Collect all sentences with speaker and begin time
    sentences = []
    for p in root.iter(f'{{{NS_TT}}}p'):
        speaker = p.get(f'{{{NS_TTM}}}agent', '')
        for span in p:
            if span.get(f'{{{NS_POD}}}unit') != 'sentence':
                continue
            begin_str = span.get('begin') or p.get('begin') or '0'
            begin = ttml_time_to_seconds(begin_str)
            words = [s.text for s in span
                     if s.get(f'{{{NS_POD}}}unit') == 'word' and s.text]
            text = ' '.join(words).strip()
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


def get_podcast_metadata(episode_id, show_id=None):
    """Query MTLibrary.sqlite for episode and show metadata.
    Falls back to the iTunes API (show lookup) when the episode is not in the local DB
    (e.g. previewed from a non-subscribed podcast)."""
    import sqlite3

    # 1. Try local SQLite
    db_path = os.path.join(PODCASTS_LIBRARY, 'Documents', 'MTLibrary.sqlite')
    row = None
    if os.path.exists(db_path):
        # Title, description and duration moved over app versions (ZCLEANEDTITLE, ZITUNESSUBTITLE and
        # ZDURATION on the episode before 2026); a layout this doesn't know falls back to iTunes below
        try:
            conn = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
            try:
                row = conn.execute('''
                    SELECT COALESCE(e.ZTITLE, e.ZITUNESTITLE), e.ZAUTHOR, d.ZPLAINTEXT,
                           m.ZDURATION, e.ZPUBDATE, e.ZGUID,
                           p.ZTITLE, p.ZFEEDURL, p.ZSTORECLEANURL,
                           e.ZSEASONNUMBER, e.ZEPISODENUMBER
                    FROM ZMTEPISODE e
                    JOIN ZMTPODCAST p ON e.ZPODCAST = p.Z_PK
                    LEFT JOIN ZMTEPISODEDESCRIPTION d ON d.Z_PK = e.ZDESCRIPTIONOBJECT
                    LEFT JOIN ZMTMEDIAENCLOSURE m ON m.Z_PK = e.ZCURRENTMEDIAENCLOSURE
                    WHERE e.ZSTORETRACKID = ?
                ''', (int(episode_id),)).fetchone()
            finally:
                conn.close()
        except sqlite3.Error as e:
            print(f'Podcasts library not readable ({e}) — using the iTunes API...', file=sys.stderr)
        if row:
            pub_unix = (row[4] + 978307200) if row[4] else None
            pub_date = datetime.fromtimestamp(pub_unix, tz=timezone.utc).strftime('%Y-%m-%d') if pub_unix else ''
            return {
                'title':       row[0] or '',
                'author':      row[1] or '',
                'description': row[2] or '',
                'duration':    row[3],
                'published':   pub_date,
                'guid':        row[5] or '',
                'show':        row[6] or '',
                'feed_url':    row[7] or '',
                'store_url':   row[8] or '',
                'season':      row[9],
                'episode':     row[10],
            }

    # 2. Fall back to iTunes show lookup (more reliable than direct episode lookup).
    # Paginates in batches of 200 until the episode is found or results are exhausted.
    if not show_id:
        return {}
    try:
        ep = None
        offset = 0
        while ep is None:
            api_url = (f'https://itunes.apple.com/lookup?id={show_id}'
                       f'&entity=podcastEpisode&limit=200&offset={offset}')
            result = curl(api_url)
            data = json.loads(result.stdout.decode('utf-8', errors='replace'))
            batch = [r for r in data.get('results', []) if r.get('kind') == 'podcast-episode']
            if not batch:
                break
            ep = next((r for r in batch if r.get('trackId') == int(episode_id)), None)
            if len(batch) < 200:
                break  # last page
            offset += 200
        if not ep:
            return {}
        duration_ms = ep.get('trackTimeMillis')
        return {
            'title':       ep.get('trackName', ''),
            'author':      ep.get('collectionName', ''),
            'description': ep.get('description', ''),
            'duration':    int(duration_ms / 1000) if duration_ms else None,
            'published':   ep.get('releaseDate', '')[:10],
            'guid':        ep.get('episodeGuid', ''),
            'show':        ep.get('collectionName', ''),
            'feed_url':    ep.get('feedUrl', ''),
            'store_url':   f'https://podcasts.apple.com/podcast/id{show_id}',
            'artwork_url': ep.get('artworkUrl600', ''),
        }
    except Exception:
        return {}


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
                        db_chapters.append({'time': fmt_tc(int(secs)), 'title': title})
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
        result = curl(feed_url)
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
        result = curl(chapters_url)
        data = json.loads(result.stdout.decode('utf-8', errors='replace'))
        chapters = [
            {
                'time':  fmt_tc(int(ch['startTime'])),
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
    show_id    = apple_show_id(url)
    chunks     = parse_ttml(ttml_path)
    if meta is None:
        meta   = get_podcast_metadata(episode_id, show_id) if episode_id else {}

    title      = meta.get('title', '')
    show       = meta.get('show', '')
    author     = meta.get('author', '') or show
    desc       = strip_timecode_lines(meta.get('description', ''))
    duration   = fmt_tc(meta['duration']) if meta.get('duration') else ''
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
        tc      = fmt_tc(secs)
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
        transcript_body = insert_chapters(transcript_body, native_chapters)

    # Gemini enrichment
    pod_content = f'Description:\n{desc}\n\nTranscript:\n{transcript_body}'
    ai_desc, ai_summary, ai_tags, ai_chapters = ai_enrich(
        title, author, pod_content, needs_chapters=not has_chapters
    )

    if not has_chapters and ai_chapters:
        transcript_body = insert_chapters(transcript_body, ai_chapters)
        has_chapters = True

    transcript_body = link_safe_headings(transcript_body)
    contents = build_index(transcript_body) or '[Chapters to be added]'
    contents_section = _toc_section(contents)

    # Frontmatter
    fm_description = ai_desc if ai_desc else '[Description to be added]'
    fm = build_frontmatter(created, ai_tags, [
        frontmatter_field('title',     title),
        f'description: {yaml_str(fm_description)}',
        frontmatter_url(url),
        frontmatter_field('show',      show),
        frontmatter_field('episode',   episode),
        frontmatter_field('published', published),
        frontmatter_field('site',      'Apple Podcasts'),
        frontmatter_field('duration',  duration),
        frontmatter_field('words',     words, quote=False) if words else None,
        method_field('podcast'),
    ])
    summary = ai_summary if ai_summary else '[Summary to be added]'
    episode_art = f'\n![Episode art]({episode_img})\n' if episode_img else ''

    return f"""{fm}

---

# {md_title(title)}

## Summary

{summary}

## Description
{episode_art}
{desc}

{contents_section}

## Transcript

{transcript_body}
"""


# ---------------------------------------------------------------------------
# Academic paper support (DOI / arXiv)
# ---------------------------------------------------------------------------

def is_pdf_url(url):
    """True for URLs or local paths ending in .pdf that aren't already handled as papers."""
    path = url if os.path.isabs(url) else urlparse(url).path
    return url in _PDF_URLS or (path.lower().endswith('.pdf') and not is_paper_url(url))

def extract_doi_from_pdf_text(text):
    """Scan text (e.g. first PDF page) for a DOI. Returns the bare DOI string or None."""
    # Match URL-formatted DOIs first (doi.org/..., dx.doi.org/...), then plain 10.xxxx/...
    patterns = [
        r'https?://(?:dx\.)?doi\.org/(10[.][0-9]{4,}(?:[.][0-9]+)*/(?:(?!["&\'<>])\S)+)',
        r'\b(10[.][0-9]{4,}(?:[.][0-9]+)*/(?:(?!["&\'<>])\S)+)\b',
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            return m.group(1).rstrip('.,;')
    return None

def is_paper_url(url):
    return (
        bool(re.match(r'https?://(dx\.)?doi\.org/', url)) or
        bool(re.match(r'https?://(www\.)?arxiv\.org/abs/', url)) or
        is_shadow_url(url) or
        is_ssrn_url(url) or
        is_academia_url(url)
    )

def is_academia_url(url):
    return bool(re.match(r'https?://(www\.)?academia\.edu/\d+', url))

def is_ssrn_url(url):
    return bool(re.search(r'ssrn\.com.*(abstract_id|abstract)=(\d+)', url, re.IGNORECASE))

def extract_ssrn_doi(url):
    m = re.search(r'(?:abstract_id|abstract)=(\d+)', url, re.IGNORECASE)
    return f'10.2139/ssrn.{m.group(1)}' if m else None

# Publisher and paper-index pages. Most carry the DOI in the URL; Elsevier uses a PII
# (looked up in Crossref, as ScienceDirect blocks scripts), Nature an article ID under
# 10.1038, and NCBI, OpenAlex and Semantic Scholar their own IDs (looked up in their
# APIs). For the rest, the page's citation_doi meta tag is read.
PAPER_SITES = (
    'sciencedirect.com', 'cell.com', 'thelancet.com',                            # Elsevier
    'link.springer.com', 'nature.com', 'biomedcentral.com', 'springeropen.com',  # Springer Nature
    'onlinelibrary.wiley.com', 'hindawi.com',                                    # Wiley
    'tandfonline.com', 'journals.sagepub.com', 'mdpi.com', 'frontiersin.org',
    'ieeexplore.ieee.org', 'pubs.acs.org', 'academic.oup.com', 'cambridge.org',
    'journals.plos.org', 'journals.lww.com', 'dl.acm.org', 'degruyter.com',
    'emerald.com', 'iopscience.iop.org', 'journals.aps.org', 'pubs.aip.org',
    'pubs.rsc.org', 'science.org', 'pnas.org', 'jstor.org', 'bmj.com',
    'jamanetwork.com', 'nejm.org', 'annualreviews.org', 'pubsonline.informs.org',
    'aeaweb.org', 'journals.uchicago.edu', 'direct.mit.edu', 'worldscientific.com',
    'epubs.siam.org', 'royalsocietypublishing.org', 'muse.jhu.edu', 'karger.com',
    'thieme-connect.com', 'brill.com',
    'nber.org', 'ncbi.nlm.nih.gov', 'europepmc.org', 'biorxiv.org', 'medrxiv.org',  # indexes and preprints
    'openalex.org', 'semanticscholar.org',
    'rfc-editor.org', 'ietf.org',                                                 # RFCs (Internet standards)
)

# Page-type suffixes publishers append after the DOI (/full, /abstract, .pdf, ...)
_DOI_TAIL = re.compile(r'(?:/(?:full|abstract|abs|pdf|epdf|pdfdirect|html|fulltext|summary|meta'
                       r'|references|figures|suppl)|\.(?:full|abstract|pdf|full-text))+$', re.IGNORECASE)

# Meta tags that carry a page's own DOI or PDF link (Google Scholar's citation_* tags,
# also used by university repositories such as DSpace, EPrints and Zenodo)
_DOI_META = ('citation_doi', 'bepress_citation_doi', 'prism.doi', 'dc.identifier', 'dcterms.identifier')
_PDF_META = ('citation_pdf_url', 'bepress_citation_pdf_url')
_PDF_URLS = set()   # PDF links without a .pdf extension, found in meta tags (see academic_target)

def _html_meta_tags(page):
    """<meta> tags of an HTML page in the form of defuddle's metaTags."""
    tags = []
    for tag in re.findall(r'<meta\b[^>]*>', page, re.IGNORECASE):
        attrs = {k.lower(): html.unescape(v) for k, _, v in re.findall(r'([\w:.-]+)\s*=\s*(["\'])(.*?)\2', tag)}
        tags.append({'name': attrs.get('name'), 'property': attrs.get('property'), 'content': attrs.get('content')})
    return tags

def _meta_values(tags, names):
    """Contents of the meta tags with these names, in the order of the names."""
    for name in names:
        for t in tags or []:
            if (t.get('name') or t.get('property') or '').lower() == name and t.get('content'):
                yield t['content'].strip()

def doi_from_meta(tags):
    """The page's own DOI from its meta tags, or None."""
    for value in _meta_values(tags, _DOI_META):
        m = re.search(r'10\.\d{4,9}/[^\s"<>]+', unquote(value))
        if m:
            return m.group(0).rstrip('.')
    return None

def academic_target(tags, page_url):
    """For a scholarly page (citation_* meta tags): its doi.org URL, else its PDF URL, else None."""
    doi = doi_from_meta(tags)
    if doi:
        return f'https://doi.org/{doi}'
    pdf = next(_meta_values(tags, _PDF_META), None)
    if pdf and ENABLE_PDF:
        pdf = urljoin(page_url, pdf)
        _PDF_URLS.add(pdf)
        return pdf
    return None

# RFC links on the RFC Editor and IETF sites: /rfc/rfc6298(.html|.txt), /info/rfc6298, /doc/(html/)rfc6298
_RFC_PATH = re.compile(r'/(?:rfc|info|doc(?:/html)?)/rfc(\d+)\b', re.IGNORECASE)


def is_paper_site(url):
    p    = urlparse(url)
    host = p.netloc.lower().split(':')[0]
    if host.endswith(('rfc-editor.org', 'ietf.org')):   # only RFCs there, not drafts or other pages
        return bool(_RFC_PATH.search(unquote(p.path)))
    return any(host == d or host.endswith('.' + d) for d in PAPER_SITES)

_MONTHS = [('january', 'jan'), ('february', 'feb'), ('march', 'mar'), ('april', 'apr'), ('may',),
           ('june', 'jun'), ('july', 'jul'), ('august', 'aug'), ('september', 'sept', 'sep'),
           ('october', 'oct'), ('november', 'nov'), ('december', 'dec')]


def _date_in_text(date, text):
    """True when a YYYY-MM-DD date is written in text (ISO, 24-02-2026, 02/24/2026, 24 February 2026,
    February 24, 2026)."""
    y, m, d = date.split('-')
    mi, di = int(m), int(d)
    num = rf'0?{di}[-/.]0?{mi}[-/.]{y}|0?{mi}/0?{di}/{y}|{y}-{m}-{d}'
    names = '|'.join(_MONTHS[mi - 1])
    words = rf'\b0?{di}\.?\s+(?:{names})\.?\s+{y}|\b(?:{names})\.?\s+0?{di}(?:st|nd|rd|th)?,?\s+{y}'
    return bool(re.search(rf'(?<!\d)(?:{num})(?!\d)|{words}', text, re.I))


def _pdf_meta_people_date(path, text):
    """Author(s) and creation date from the PDF's metadata (pdfinfo), kept only when the document
    backs them up: a name whose last name appears in it, a date written out in it. Editor names
    ('Microsoft Word', 'Owner'), user names and dates of exporting or scanning are dropped."""
    if not shutil.which('pdfinfo'):
        return [], ''
    try:
        out = subprocess.run(['pdfinfo', '-isodates', path], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return [], ''
    field = lambda k: m.group(1).strip() if (m := re.search(rf'^{k}:\s*(.+)$', out, re.M)) else ''
    seen = (text[:6000] + '\n' + text[-3000:]).lower()   # title page and signature
    raw = field('Author')
    parts = re.split(r'\s*;\s*|\s+(?:and|&)\s+', raw)
    if len(parts) == 1 and raw.count(',') == 1:           # "Hemert, Albert van" -> "Albert van Hemert"
        last, first = (p.strip() for p in raw.split(','))
        if first and len(last.split()) <= 2 and len(first.split()) <= 3:
            parts = [f'{first} {last}']
    elif len(parts) == 1 and ',' in raw and all(len(p.split()) >= 2 for p in raw.split(',')):
        parts = [p.strip() for p in raw.split(',')]
    authors = []
    for name in parts:
        words = name.split()
        if (2 <= len(words) <= 4 and all(re.fullmatch(r"[^\W\d_][\w.'’-]*", w) for w in words)
                and not re.search(r'microsoft|windows|adobe|acrobat|owner|admin|user|unknown|author', name, re.I)
                and len(words[-1]) > 1 and words[-1].lower() in seen):
            authors.append(name)
    date = field('CreationDate')[:10]
    if not (re.fullmatch(r'\d{4}-\d{2}-\d{2}', date) and _date_in_text(date, text)):
        date = ''
    return authors, date

def _pdf_meta_title(path, raw=False):
    """The PDF's own Title metadata (pdfinfo), unless it is empty, a file name or an ID
    (raw=True returns it as is)."""
    if not shutil.which('pdfinfo'):
        return ''
    try:
        out = subprocess.run(['pdfinfo', path], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ''
    m = re.search(r'^Title:\s*(.+)$', out, re.M)
    title = m.group(1).strip() if m else ''
    if raw:
        return title
    if len(title) < 10 or re.match(r'(PII|DOI)\b', title, re.I) or re.search(r'\.(pdf|docx?|tex|dvi)$|^Microsoft Word|^untitled', title, re.I):
        return ''
    return title

def _pdf_first_line_title(path):
    """The first line of the PDF's text layer when it reads like a title (2–15 words, no closing full stop,
    not a page number, date or link), or ''. Marker can drop a title at the top of a page as a page header
    ('Nasdaq’s List of Fifth Character Symbol Suffixes')."""
    line = next((l.strip() for l in _pdf_first_pages_text(path).splitlines() if l.strip()), '')
    words = line.split()
    if not 2 <= len(words) <= 15 or line.endswith('.') or re.search(r'https?://|www\.|@|^page\b|^\d', line, re.I) \
            or len(re.findall(r'\d', line)) > 6:   # a stamp or reference number ('Release 2002/01/11 : CIA-RDP84-…')
        return ''
    return line if any(len(w) >= 4 and w.isalpha() for w in words) else ''

def _title_on_pages(title, text):
    """True when this title appears in the text (letters and digits only, so line breaks don't matter)."""
    key = re.sub(r'[^a-z0-9]', '', _slug(title or ''))
    return len(key) >= 15 and key in re.sub(r'[^a-z0-9]', '', _slug(text or ''))

def _crossref_hit_on_pages(item, text):
    """True when a Crossref search result is this PDF: its title is on the pages, and a short title
    (under 4 words, like the book chapters 'Table of Contents' or 'Frequently Asked Questions', which
    any manual carries) only with one of its authors' surnames on the pages too."""
    title = _crossref_text(' '.join(item.get('title') or []))
    if not _title_on_pages(title, text):
        return False
    if len([w for w in re.findall(r'[a-z0-9]+', _slug(title)) if len(w) > 1]) >= 4:
        return True
    page = set(re.findall(r'[a-z0-9]+', _slug(text or '')))
    return any(len(s) > 2 and s in page for a in item.get('author') or []
               for s in re.findall(r'[a-z0-9]+', _slug(a.get('family', ''))))

def crossref_doi_for_pdf(text, hint='', name=''):
    """DOI for a PDF without a printed one: search Crossref with its title (or first-page
    text) and accept a result only if that result's title appears on the PDF's first pages.
    name: the PDF's file name; publishers' download names carry an ID (Elsevier
    1-s2.0-{PII}-main.pdf, SSRN ssrn-{id}.pdf, arXiv {id}v2.pdf)."""
    m = re.match(r'1-s2\.0-(S?[0-9X]{16,17})', name or '', re.I)
    if m:
        pii = m.group(1).upper()
        doi = _crossref_pii_doi(pii if pii.startswith('S') else 'S' + pii) or _crossref_pii_doi(pii.lstrip('S'))
        if doi:
            return doi
    m = re.match(r'ssrn[-_](?:id)?(\d{4,8})\b', name or '', re.I)
    if m and _title_on_pages((get_paper_metadata(f'10.2139/ssrn.{m.group(1)}') or {}).get('title', ''), text):
        return f'10.2139/ssrn.{m.group(1)}'
    m = re.match(r'(\d{4}\.\d{4,5})(?:v\d+)?\.pdf$', name or '', re.I)
    if m:
        # An arXiv copy of a published paper: the journal's DOI (with Crossref's metadata) when arXiv
        # or DataCite names one and its title is on the PDF, else the arXiv DOI
        journal = _get_paper_metadata_arxiv(m.group(1)).get('journal_doi', '')
        if journal and _title_on_pages((get_paper_metadata(journal) or {}).get('title', ''), text):
            return journal
        return f'10.48550/arXiv.{m.group(1)}'
    # Elsevier PIIs, e.g. 0304-405X(81)90020-9 (often the PDF's Title) or S0304405X14001548
    for src in (hint, text):
        m = re.search(r'\b(S?\d{4}-?\d{3}[\dX]\(\d\d\)\d{5}-?[\dX]|S\d{4}\d{3}[\dX]\d{8}[\dX])', src or '')
        if m:
            doi = _crossref_pii_doi(re.sub(r'[^0-9A-Za-z]', '', m.group(1)).upper())
            if doi:
                return doi
    clean_hint = '' if re.match(r'(PII|DOI)\b', hint or '', re.I) else hint
    for query in dict.fromkeys(q for q in (clean_hint, re.sub(r'\s+', ' ', text or '')[:300]) if q and q.strip()):
        msg = _crossref(f'works?query.bibliographic={quote(query)}&rows=5&select=DOI,title,author')
        hits = [item['DOI'] for item in (msg or {}).get('items', []) if _crossref_hit_on_pages(item, text)]
        if hits:
            # Several versions (working paper, journal article): prefer the one whose DOI
            # ends in the file name, e.g. hhx084.pdf -> 10.1093/rfs/hhx084
            stem = os.path.splitext(name or '')[0].lower()
            named = [h for h in hits if len(stem) >= 5 and h.lower().rsplit('/', 1)[-1].endswith(stem)]
            return (named or hits)[0]
    return None

def _crossref(path, max_time=15):
    """GET a Crossref API path and return its 'message', or None. Retried with a growing, random wait:
    the public API allows only 3 requests at a time and answers more (a batch's parallel runs) with
    429 Too Many Requests, without a Retry-After; it also occasionally doesn't answer."""
    for attempt in range(6):
        try:
            r = curl(f'https://api.crossref.org/{path}', '-H', f'User-Agent: {CRAWLER_AGENT}',
                     '-w', '\n%{http_code}', max_time=max_time)
            body, _, status = r.stdout.decode('utf-8', errors='replace').rpartition('\n')
            if status in ('400', '404'):   # unknown DOI or bad query: asking again won't help
                return None
            return json.loads(body)['message']
        except Exception:
            if attempt < 5:
                time.sleep(min(2 ** attempt, 10) * (0.5 + random.random()))
    print(f'Crossref did not answer for {path}', file=sys.stderr)
    return None

def _get_json(url):
    """GET a JSON API, or None."""
    try:
        r = curl(url, '-A', CRAWLER_AGENT)
        return json.loads(r.stdout.decode('utf-8', errors='replace'))
    except Exception:
        return None

def _ncbi_doi(path):
    """DOI for a PubMed, PMC or Europe PMC article page, via NCBI's APIs, or None."""
    m = re.search(r'\b(PMC\d+)', path, re.IGNORECASE)
    if m:
        data = _get_json('https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/'
                         f'?ids={m.group(1).upper()}&format=json&tool=defuddle')
        recs = (data or {}).get('records') or [{}]
        return recs[0].get('doi')
    m = re.match(r'/(?:article/MED/|abstract/MED/)?(\d{5,9})\b', path, re.IGNORECASE)
    if m:
        data = _get_json('https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi'
                         f'?db=pubmed&id={m.group(1)}&retmode=json&tool=defuddle')
        ids = ((data or {}).get('result') or {}).get(m.group(1), {}).get('articleids', [])
        return next((i['value'] for i in ids if i.get('idtype') == 'doi'), None)
    return None

def _index_doi(host, path):
    """DOI for an OpenAlex or Semantic Scholar work page, or None (arXiv papers get their arXiv DOI)."""
    if host.endswith('openalex.org'):
        m = re.search(r'\b(W\d+)', path)
        data = _get_json(f'https://api.openalex.org/works/{m.group(1)}?select=doi,ids') if m else None
        doi = (data or {}).get('doi') or ''
        return re.sub(r'^https?://doi\.org/', '', doi) or None
    m = re.search(r'\b([0-9a-f]{40})\b', path)
    if m:
        data = _get_json(f'https://api.semanticscholar.org/graph/v1/paper/{m.group(1)}?fields=externalIds')
        ids = (data or {}).get('externalIds') or {}
        if ids.get('DOI'):
            return ids['DOI']
        if ids.get('ArXiv'):
            return f'10.48550/arXiv.{ids["ArXiv"]}'
    return None

def _crossref_pii_doi(pii):
    """DOI for an Elsevier PII via Crossref's alternative-id field, or None."""
    msg = _crossref(f'works?filter=alternative-id:{pii}&rows=1&select=DOI')
    return msg['items'][0]['DOI'] if msg and msg.get('items') else None

def _mdpi_doi(path):
    """MDPI: /{issn}/{volume}/{issue}/{article} -> 10.3390/{journal code}{vv}{ii}{aaaa}.
    The journal code (e.g. 'su') comes from any DOI of that journal in Crossref."""
    m = re.match(r'/(\d{4}-\d{3}[\dX])/(\d+)/(\d+)/(\d+)', path)
    if not m:
        return None
    issn, vol, issue, art = m.groups()
    msg  = _crossref(f'journals/{issn}/works?rows=1&select=DOI')
    code = re.match(r'10\.3390/([a-z]+)', msg['items'][0]['DOI']) if msg and msg.get('items') else None
    if not code:
        return None
    doi = f'10.3390/{code.group(1)}{int(vol):02d}{int(issue):02d}{int(art):04d}'
    return doi if _crossref(f'works/{doi}') else None

def paper_site_doi(url):
    """DOI for a publisher article page (see PAPER_SITES), or None."""
    p      = urlparse(url)
    path   = unquote(p.path)
    target = path + ('?' + unquote(p.query) if p.query else '')
    m = re.search(r'\b(10\.\d{4,9}/[^?#&\s]+)', target)
    if m:
        doi = _DOI_TAIL.sub('', m.group(1)).rstrip('/.')
        return re.sub(r'v\d+$', '', doi) if doi.startswith('10.1101/') else doi   # bioRxiv versions
    host = p.netloc.lower()
    if host.endswith(('rfc-editor.org', 'ietf.org')):
        # RFCs (see _RFC_PATH) -> 10.17487/RFC6298
        m = _RFC_PATH.search(path)
        if m:
            return f'10.17487/RFC{int(m.group(1))}'
    if host.endswith('nber.org'):
        m = re.search(r'/(w\d{3,6})\b', path)
        if m:
            return f'10.3386/{m.group(1)}'
    if host.endswith(('ncbi.nlm.nih.gov', 'europepmc.org')):
        return _ncbi_doi(path)
    if host.endswith(('openalex.org', 'semanticscholar.org')):
        return _index_doi(host, path)
    # Elsevier: /pii/S1703494920300384, or Cell/Lancet style S0092-8674(11)00127-9
    m = (re.search(r'/pii/([A-Z0-9]+)', path, re.IGNORECASE) or
         re.search(r'/(S\d{4}-?\d{3}[\dX]\(\d\d\)\d{5}-?[\dX])', path, re.IGNORECASE))
    if m:
        doi = _crossref_pii_doi(re.sub(r'[^0-9A-Za-z]', '', m.group(1)).upper())
        if doi:
            return doi
    if p.netloc.lower().endswith('nature.com'):
        m = re.match(r'/articles/([A-Za-z0-9.\-]+)$', path)
        if m:
            return f'10.1038/{m.group(1)}'
    if p.netloc.lower().endswith('mdpi.com'):
        doi = _mdpi_doi(path)
        if doi:
            return doi
    if p.netloc.lower().endswith('jstor.org'):
        # Many (not all) JSTOR items are registered as 10.2307/{stable id}
        m = re.match(r'/stable/(?:pdf/)?(\d+)', path)
        if m and _crossref(f'works/10.2307/{m.group(1)}'):
            return f'10.2307/{m.group(1)}'
    page, _ = fetch_page(url)
    doi = doi_from_meta(_html_meta_tags(page))
    if doi:
        return doi
    m = re.search(r'"doi"\s*:\s*"(10\.\d{4,9}/[^"]+)"', page)   # IEEE Xplore page metadata
    return m.group(1) if m else None

def extract_academia_pdf_url(url):
    """Fetch an Academia.edu page and return (pdf_url, doi). Either may be None."""
    result = curl(url, '-A', 'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)')
    html = result.stdout.decode('utf-8', errors='replace')
    pdf_url = None
    for pattern in [
        r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']',
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']',
        r'"pdf_url"\s*:\s*"([^"]+)"',
        r'href=["\']([^"\']+\.pdf(?:[^"\']*)?)["\']',
    ]:
        m = re.search(pattern, html, re.IGNORECASE)
        if m:
            pdf_url = m.group(1)
            break
    doi = None
    m = re.search(r'<meta[^>]+name=["\']citation_doi["\'][^>]+content=["\']([^"\']+)["\']', html, re.IGNORECASE)
    if not m:
        m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_doi["\']', html, re.IGNORECASE)
    if m:
        doi = m.group(1).strip()
    return pdf_url, doi

def is_shadow_url(url):
    return bool(SHADOW_BASE_URL) and url.startswith(SHADOW_BASE_URL.rstrip('/'))

def extract_doi_from_shadow(url):
    path = url[len(SHADOW_BASE_URL.rstrip('/')):].lstrip('/')
    return path if path.startswith('10.') else None

def extract_doi(url):
    m = re.match(r'https?://(?:dx\.)?doi\.org/(.+)', url)
    return m.group(1) if m else None

def extract_arxiv_id_from_doi(doi):
    m = re.search(r'arXiv\.(\d{4}\.\d{4,5})', doi, re.IGNORECASE)
    return m.group(1) if m else None

def extract_arxiv_id_from_url(url):
    m = re.search(r'arxiv\.org/abs/(\d{4}\.\d{4,5}(?:v\d+)?)', url)
    return m.group(1) if m else None

def _arxiv_datacite(arxiv_id):
    """An arXiv paper's metadata from DataCite, which registers arXiv's DOIs: title, authors, year
    and the DOI of the published version (journal_doi), or {}. The fallback when the arXiv API is busy
    (it answers 429/503 under load)."""
    try:
        r = curl(f'https://api.datacite.org/dois/10.48550/arxiv.{arxiv_id}', max_time=15)
        a = json.loads(r.stdout or b'{}')['data']['attributes']
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return {}
    authors = []
    for c in a.get('creators') or []:
        name = f'{c.get("givenName", "")} {c.get("familyName", "")}'.strip() or c.get('name', '')
        if ',' in name and not c.get('givenName'):
            last, first = name.split(',', 1)
            name = f'{first.strip()} {last.strip()}'
        if name := _clean_author(name):
            authors.append(name)
    dates = {d.get('dateType'): d.get('date', '') for d in a.get('dates') or []}
    version = next((r['relatedIdentifier'] for r in a.get('relatedIdentifiers') or []
                    if r.get('relationType') == 'IsVersionOf' and r.get('relatedIdentifierType') == 'DOI'), '')
    return {'title': re.sub(r'\s+', ' ', ((a.get('titles') or [{}])[0].get('title') or '')).strip(), 'authors': authors,
            'published': (dates.get('Submitted') or str(a.get('publicationYear') or ''))[:10],
            'journal': '', 'doi': f'10.48550/arXiv.{arxiv_id}', 'journal_doi': version}


def _get_paper_metadata_arxiv(arxiv_id):
    """Fetch paper metadata from the arXiv API (Atom feed), else from DataCite."""
    try:
        import xml.etree.ElementTree as ET
        result = curl(f'https://export.arxiv.org/api/query?id_list={arxiv_id}', max_time=10)
        root = ET.fromstring(result.stdout.decode('utf-8', errors='replace'))
        ns = {'atom': 'http://www.w3.org/2005/Atom',
              'arxiv': 'http://arxiv.org/schemas/atom'}
        entry = root.find('atom:entry', ns)
        if entry is None:
            return _arxiv_datacite(arxiv_id)
        title = (entry.findtext('atom:title', '', ns) or '').strip().replace('\n', ' ')
        authors = []
        for a in entry.findall('atom:author', ns):
            name = _clean_author(a.findtext('atom:name', '', ns) or '')
            if name:
                authors.append(name)
        published = (entry.findtext('atom:published', '', ns) or '')[:10]
        journal_ref = (entry.findtext('arxiv:journal_ref', '', ns) or '').strip()
        if not title:
            return _arxiv_datacite(arxiv_id)
        return {'title': title, 'authors': authors, 'published': published,
                'journal': journal_ref, 'doi': f'10.48550/arXiv.{arxiv_id}',
                'journal_doi': (entry.findtext('arxiv:doi', '', ns) or '').strip()}
    except Exception:
        return _arxiv_datacite(arxiv_id)   # busy (429/503 is not XML) or unreachable

_NAME_PARTICLES = {'van', 'von', 'der', 'den', 'de', 'del', 'della', 'di', 'da', 'du', 'la', 'le', 'ten', 'ter'}

def _clean_author(name):
    """Tidy an author name from Crossref/arXiv: 'A.Craig' -> 'A. Craig', and names in
    capitals ('ROBERT A. SCHWARTZ') -> 'Robert A. Schwartz' (keeping McX, O'X, van der)."""
    name = re.sub(r'\s+', ' ', name).strip()
    name = re.sub(r'\b([A-Z])\.(?=[A-Z][a-z])', r'\1. ', name)
    letters = [c for c in name if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        def word(w, first):
            if not first and w.lower() in _NAME_PARTICLES:
                return w.lower()
            w = '-'.join(p[:1] + p[1:].lower() for p in w.split('-'))
            return re.sub(r"^(Mc|O')([a-z])", lambda m: m.group(1) + m.group(2).upper(), w)
        name = ' '.join(word(w, i == 0) for i, w in enumerate(name.split()))
    return name

def _crossref_text(text):
    """A Crossref title without its markup: <i>, <b>, <sub>, <sup>, <scp>, MathML and the like, with
    the space Crossref leaves before a small-caps part (C <scp>oz</scp> -> Coz)."""
    text = re.sub(r'(?<=\b[A-Z])\s+(?=<scp>)', '', text or '')   # also a line break and indent before it
    text = html.unescape(re.sub(r'<[^>]+>', '', text))
    return re.sub(r'\s+', ' ', text).strip()


# Title case for titles registered in capitals: small words stay lower case except first, last and
# after a colon; abbreviations (no vowel, a digit, or listed) stay in capitals
_TITLE_SMALL = {'a', 'an', 'the', 'and', 'but', 'or', 'nor', 'for', 'so', 'yet', 'as', 'at', 'by', 'from', 'in',
                'into', 'of', 'off', 'on', 'onto', 'per', 'to', 'up', 'upon', 'via', 'with', 'vs', 'versus', 'than'}
_TITLE_ABBREVIATIONS = {'ARMA', 'ARIMA', 'GARCH', 'ARCH', 'VAR', 'VAR(1)', 'VWAP', 'TWAP', 'ETF', 'ETFS', 'OU', 'US', 'USA',
                        'UK', 'EU', 'NYSE', 'NASDAQ', 'IPO', 'CEO', 'CAPM', 'APT', 'OLS', 'GMM', 'PCA', 'NBER', 'IMF', 'ECB',
                        'FX', 'OTC', 'LOB', 'HFT', 'TCP', 'IP', 'HTTP', 'API', 'CPU', 'GPU', 'SQL', 'NUMA', 'SIMD', 'AI', 'ML',
                        'II', 'III', 'IV', 'VI', 'VII', 'VIII', 'IX', 'XI', 'XII', 'PDE', 'SDE', 'ODE', 'MCMC', 'LSTM',
                        'ISO', 'IEC', 'ANSI', 'NISO', 'DIN', 'EN', 'NEN', 'BS', 'ASTM', 'IEEE', 'ITU', 'IETF', 'RFC', 'UN'}


def title_case(title):
    """A title written entirely in capitals ('OPTIMAL MEAN REVERSION TRADING WITH TRANSACTION COSTS') or in
    lower case (Crossref subtitles) in title case ('Optimal Mean Reversion Trading with Transaction
    Costs'); any other title unchanged."""
    letters = [c for c in title if c.isalpha()]
    lower = len(letters) >= 8 and sum(c.islower() for c in letters) == len(letters)   # all lower case (a subtitle)
    if not lower and (len(letters) < 8 or sum(c.isupper() for c in letters) < 0.9 * len(letters)):
        return title
    if len([w for w in re.findall(r'[A-Za-z]{4,}', title) if w.upper() not in _TITLE_ABBREVIATIONS]) < 2:
        return title      # mostly codes and numbers (DIN EN ISO 3166-1:2007): not a sentence
    words = title.split(' ')
    out = []
    for i, word in enumerate(words):
        bare = re.sub(r'^\W+|\W+$', '', word)
        after_colon = i > 0 and re.search(r'[:—–?!]$', words[i - 1])
        def part(w, small_ok):
            core = re.sub(r'\W', '', w)
            if core.upper() in _TITLE_ABBREVIATIONS or re.search(r'\d', core) or (len(core) > 1 and not re.search(r'[AEIOUY]', core.upper())):
                return w.upper()
            if small_ok and core.lower() in _TITLE_SMALL:
                return w.lower()
            return re.sub(r'[A-Za-z][^\W\d_]*', lambda m: m.group(0)[0].upper() + m.group(0)[1:].lower(), w, count=1) \
                if re.match(r'\W*[A-Za-z]', w) else w.lower()
        small_ok = 0 < i < len(words) - 1 and not after_colon and bool(bare)
        out.append('/'.join('-'.join(part(w, small_ok and j == 0 and '-' not in word and '/' not in word)
                                     for j, w in enumerate(piece.split('-'))) for piece in word.split('/')))
    return ' '.join(out)


def get_paper_metadata(doi):
    """Fetch paper metadata from CrossRef API, with arXiv API fallback."""
    # For arXiv DOIs (10.48550/arXiv.XXXX), use the arXiv API directly
    arxiv_id = extract_arxiv_id_from_doi(doi)
    if arxiv_id:
        return _get_paper_metadata_arxiv(arxiv_id)
    try:
        work = _crossref(f'works/{doi}', max_time=10)
        if not isinstance(work, dict):
            return {}
        title = title_case(_crossref_text(' '.join(work.get('title', ['']))))
        # Crossref keeps a subtitle apart ('Coz' + 'finding code that counts with causal profiling')
        subtitle = title_case(_crossref_text(' '.join(work.get('subtitle') or [])))
        if subtitle and subtitle.lower() not in title.lower():
            title = f'{title.rstrip(":")}{"" if title.endswith(("?", "!")) else ":"} {subtitle}'
        title = re.sub('[\u2010\u2011]', '-', title)   # Crossref's Unicode hyphens
        title = ieee_symbols(title)                      # IEEE titles: 'The /spl phi/ accrual…'
        authors = []
        for a in work.get('author', []):
            name = _clean_author(f'{a.get("given", "")} {a.get("family", "")}')
            if name:
                authors.append(name)
        date_parts = (work.get('published') or work.get('issued') or {}).get('date-parts', [[]])[0]
        if len(date_parts) >= 3:
            pub_date = f'{date_parts[0]:04d}-{date_parts[1]:02d}-{date_parts[2]:02d}'
        elif len(date_parts) == 2:
            pub_date = f'{date_parts[0]:04d}-{date_parts[1]:02d}'
        elif len(date_parts) == 1:
            pub_date = str(date_parts[0])
        else:
            pub_date = ''
        container = work.get('container-title', [])
        journal = _crossref_text(container[0]) if container else work.get('publisher', '')
        issns = sorted(work.get('issn-type') or [], key=lambda i: i.get('type') != 'print')
        return {'title': title, 'authors': authors, 'published': pub_date,
                'journal': journal, 'doi': doi, 'type': work.get('type', ''), 'isbns': work.get('ISBN') or [],
                'issns': [i['value'] for i in issns if i.get('value')] or work.get('ISSN') or []}
    except Exception:
        return {}

def find_arxiv_id(doi):
    """Look up arXiv preprint for a DOI via Semantic Scholar."""
    try:
        result = curl(f'https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}?fields=externalIds', max_time=10)
        data = json.loads(result.stdout.decode('utf-8', errors='replace'))
        return data.get('externalIds', {}).get('ArXiv')
    except Exception:
        return None

def get_arxiv_latex(arxiv_id, tmp_dir):
    """Download arXiv LaTeX source and return path to main .tex file."""
    import tarfile as tarmod, gzip as gzmod
    src_path = os.path.join(tmp_dir, 'source.bin')
    curl(f'https://arxiv.org/e-print/{arxiv_id}', '-o', src_path, max_time=30, capture=False)
    if not os.path.exists(src_path) or os.path.getsize(src_path) < 100:
        return None
    extract_dir = os.path.join(tmp_dir, 'source')
    os.makedirs(extract_dir, exist_ok=True)
    try:
        with tarmod.open(src_path) as tf:
            tf.extractall(extract_dir)
    except Exception:
        try:
            with gzmod.open(src_path) as gz:
                tex_path = os.path.join(extract_dir, 'main.tex')
                with open(tex_path, 'wb') as f:
                    f.write(gz.read())
                return tex_path
        except Exception:
            return None
    tex_files = []
    for root, _, files in os.walk(extract_dir):
        for fname in files:
            if not fname.endswith('.tex'):
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, 'r', errors='ignore') as f:
                    # anywhere outside a comment: templates (IEEEtran) open with a long comment block
                    if re.search(r'^[ \t]*\\documentclass', f.read(), re.M):
                        tex_files.append(fpath)
            except Exception:
                pass
    if not tex_files:
        return None
    for preferred in ('main.tex', 'paper.tex', 'article.tex', 'ms.tex'):
        for p in tex_files:
            if os.path.basename(p) == preferred:
                return p
    return tex_files[0]

_PANDOC_KNOWN_ENVS = {
    'document', 'abstract', 'itemize', 'enumerate', 'description',
    'verbatim', 'lstlisting', 'minted', 'quote', 'quotation', 'verse',
    'flushleft', 'flushright', 'center', 'minipage',
    'figure', 'figure*', 'table', 'table*', 'tabular', 'tabular*', 'array',
    'equation', 'equation*', 'align', 'align*', 'gather', 'gather*',
    'multline', 'multline*', 'split', 'cases',
    'pmatrix', 'bmatrix', 'vmatrix', 'Vmatrix', 'matrix', 'smallmatrix',
    'theorem', 'lemma', 'corollary', 'proposition', 'conjecture',
    'definition', 'example', 'remark', 'note', 'exercise', 'problem',
    'proof', 'solution',
    'thebibliography', 'tikzpicture', 'frame',
}

# Common shorthand theorem environments → pandoc-known equivalents
_THEOREM_ENV_MAP = {
    'thm': 'theorem', 'lem': 'lemma', 'cor': 'corollary', 'prop': 'proposition',
    'rem': 'remark', 'defi': 'definition', 'defn': 'definition', 'ex': 'example',
    'conj': 'conjecture', 'obs': 'remark', 'claim': 'theorem', 'fact': 'remark',
    'hyp': 'conjecture', 'ass': 'remark', 'prp': 'proposition',
}

def _expand_simple_macros(content):
    """Expand zero- and one-argument \\newcommand macros (single pass, non-recursive).

    Only expands macros declared in the same file.  Handles the common pattern
    of equation shorthand macros, e.g.:
        \\newcommand{\\eq}[1]{\\begin{equation}\\label{#1}\\quad}
        \\newcommand{\\en}{\\end{equation}}
    so that \\eq{BC} → \\begin{equation}\\label{BC}\\quad and \\en → \\end{equation},
    allowing _collect_labels to correctly track equation counters and labels.

    The \\newcommand definition lines are removed before expansion so that macros
    do not expand inside their own definitions.
    """
    def _brace_end(s, pos):
        """Return the index after the closing '}' of a brace group starting at pos."""
        if pos >= len(s) or s[pos] != '{':
            return pos
        depth = 0
        for i in range(pos, len(s)):
            if s[i] == '{':
                depth += 1
            elif s[i] == '}':
                depth -= 1
                if depth == 0:
                    return i + 1
        return len(s)

    macros_0, macros_1 = {}, {}
    def_spans = []  # (start, end) of each \newcommand block to strip

    for m in re.finditer(r'\\newcommand\s*\{\\(\w+)\}', content):
        name, pos = m.group(1), m.end()
        n_args = 0
        an = re.match(r'\s*\[(\d)\]', content[pos:])
        if an:
            n_args, pos = int(an.group(1)), pos + an.end()
        while pos < len(content) and content[pos] in ' \t\n':
            pos += 1
        if pos >= len(content) or content[pos] != '{':
            continue
        defn_start = pos + 1
        defn_end = _brace_end(content, pos)
        defn = content[defn_start:defn_end - 1]
        # Skip past optional trailing newline so blank lines aren't left behind
        span_end = defn_end
        if span_end < len(content) and content[span_end] == '\n':
            span_end += 1
        def_spans.append((m.start(), span_end))
        if n_args > 1:
            continue
        (macros_1 if n_args == 1 else macros_0)[name] = defn

    # Remove \newcommand definitions so they don't self-expand
    if def_spans:
        parts = []
        prev = 0
        for start, end in sorted(def_spans):
            parts.append(content[prev:start])
            prev = end
        parts.append(content[prev:])
        content = ''.join(parts)

    # Expand 1-arg macros (longest name first to avoid partial matches)
    for name in sorted(macros_1, key=len, reverse=True):
        defn = macros_1[name]
        # LaTeX tokenises \command{arg} with implicit spacing, but string
        # substitution doesn't.  Add a space before #1 when preceded by a
        # letter (end of a command name) so e.g. \langle#1 → \langle #1,
        # preventing \langleAx from being read as a single command name.
        safe_defn = re.sub(r'(?<=[a-zA-Z])#1', ' #1', defn)
        content = re.sub(
            r'\\' + re.escape(name) + r'\{([^{}]*)\}',
            lambda m, d=safe_defn: d.replace('#1', m.group(1)), content)

    # Expand 0-arg macros
    for name in sorted(macros_0, key=len, reverse=True):
        defn = macros_0[name]
        content = re.sub(
            r'\\' + re.escape(name) + r'(?![a-zA-Z])',
            lambda m, d=defn: d, content)

    return content


def _inline_inputs(content, source_dir, depth=0, dirs=None):
    """Replace \\input/\\include of .tex files in the source folder with their text, so figures and
    labels in separate files are numbered together. Also found in the folders of \\graphicspath
    (which a paper can make \\input's search path too)."""
    if dirs is None:
        m = re.search(r'^[^%\n]*\\graphicspath\{((?:\{[^}]*\})+)\}', content, re.MULTILINE)
        dirs = [''] + (re.findall(r'\{([^}]*)\}', m.group(1)) if m else [])
    root = os.path.realpath(source_dir)
    def _sub(m):
        name = m.group(2).strip()
        name = name if name.endswith('.tex') else name + '.tex'
        path = next((p for p in (os.path.realpath(os.path.join(source_dir, d, name)) for d in dirs)
                     if p.startswith(root + os.sep) and os.path.isfile(p)), None)
        if depth >= 5 or not path:
            return m.group(0)
        with open(path, encoding='utf-8', errors='replace') as f:
            return m.group(1) + _inline_inputs(f.read(), source_dir, depth + 1, dirs)
    return re.sub(r'^([^%\n]*)\\(?:input|include)\{([^}]+)\}', _sub, content, flags=re.MULTILINE)


def _braced_end(text, i):
    """Index just after the {…} group that opens at text[i] (nested braces counted), or -1."""
    depth = 0
    for j in range(i, len(text)):
        c = text[j]
        if c == '\\':
            continue
        if c == '{' and (j == 0 or text[j - 1] != '\\'):
            depth += 1
        elif c == '}' and text[j - 1] != '\\':
            depth -= 1
            if depth == 0:
                return j + 1
    return -1


def _source_macros(content, source_dir):
    """Simple macros the paper defines (\\newcommand, \\renewcommand, \\providecommand, \\def,
    \\DeclareMathOperator) in its main file or its own style files (\\usepackage{x} with x.sty in the
    source folder), as {name: (number of arguments, body)}; only those the paper uses, and what they use."""
    texts = [content]
    root = os.path.realpath(source_dir)
    for m in re.finditer(r'^[^%\n]*\\usepackage(?:\[[^\]]*\])?\{([^}]+)\}', content, re.MULTILINE):
        for name in (n.strip() for n in m.group(1).split(',')):
            path = os.path.realpath(os.path.join(source_dir, name + '.sty'))
            if path.startswith(root + os.sep) and os.path.isfile(path):
                with open(path, encoding='utf-8', errors='replace') as f:
                    texts.append(f.read())
    defs = {}
    for text in texts:
        text = re.sub(r'(?<!\\)%.*', '', text)
        for d in re.finditer(r'\\(?:(?:new|renew|provide)command\*?\s*\{?(\\[a-zA-Z]+)\}?\s*(?:\[(\d)\])?'
                             r'|def\s*(\\[a-zA-Z]+)((?:#\d)*)|(DeclareMathOperator)\*?\s*\{(\\[a-zA-Z]+)\})\s*(?=\{)', text):
            end = _braced_end(text, d.end())
            if end < 0 or '@' in text[d.start():end]:
                continue
            body = text[d.end() + 1:end - 1]
            if d.group(5):                        # \DeclareMathOperator{\diag}{diag}
                name, nargs, body = d.group(6), 0, r'\operatorname{' + body + '}'
            else:
                name = d.group(1) or d.group(3)
                nargs = int(d.group(2) or 0) if d.group(1) else len(re.findall(r'#\d', d.group(4) or ''))
            defs.setdefault(name, (nargs, body))
    used, todo = set(), set(re.findall(r'\\[a-zA-Z]+', content)) & set(defs)
    while todo:
        used |= todo
        todo = {c for n in todo for c in re.findall(r'\\[a-zA-Z]+', defs[n][1]) if c in defs} - used
    return {n: defs[n] for n in used}


def _expand_macros(md, macros):
    """The paper's own macros (_source_macros) written out in the markdown's math ($…$ and $$…$$),
    for when pandoc couldn't expand them (it skips style files, and its fallback mode expands nothing)."""
    if not macros:
        return md
    call = re.compile(r'(' + '|'.join(re.escape(n) for n in sorted(macros, key=len, reverse=True)) + r')(?![a-zA-Z])')
    def expand(tex):
        for _ in range(5):                        # macros that use other macros
            out, pos, changed = [], 0, False
            for m in call.finditer(tex):
                if m.start() < pos:
                    continue
                nargs, body = macros[m.group(1)]
                i, args = m.end(), []
                for _ in range(nargs):
                    while i < len(tex) and tex[i] == ' ':
                        i += 1
                    end = _braced_end(tex, i) if i < len(tex) and tex[i] == '{' else -1
                    args.append(tex[i + 1:end - 1] if end > 0 else tex[i:i + 1])
                    i = end if end > 0 else i + 1
                for k, a in enumerate(args, 1):
                    body = body.replace(f'#{k}', a)
                out += [tex[pos:m.start()], '{' + body + '}' if nargs else body + ('' if re.match(r'[^a-zA-Z]', body[-1:] or ' ') else ' ')]
                pos, changed = i, True
            tex = ''.join(out) + tex[pos:]
            if not changed:
                break
        return tex
    return re.sub(r'\$\$.*?\$\$|\$[^$\n]+\$', lambda m: expand(m.group(0)), md, flags=re.S)

def _strip_ensuremath(md):
    """\\ensuremath{x} -> {x}: it only matters outside math, and MathJax doesn't know it."""
    while (i := md.find('\\ensuremath{')) >= 0:
        end = _braced_end(md, i + len('\\ensuremath'))
        if end < 0:
            break
        md = md[:i] + md[i + len('\\ensuremath'):end] + md[end:]
    return md


def _number_figures(content):
    """Prefix each figure caption with "Figure N." the way LaTeX numbers it (pandoc drops the number).
    Sub-figure captions are left alone. Returns (content, {label: number})."""
    content = re.sub(r'^[ \t]*%.*\n', '', content, flags=re.MULTILINE)
    content = re.sub(r'\\iffalse\b.*?\\fi\b', '', content, flags=re.DOTALL)
    labels = {}
    count = [0]

    def _number(fig):
        block = fig.group(0)
        # Sub-figures, and algorithms or tables placed inside a figure, have their own captions
        nested = [s.span() for s in re.finditer(r'\\begin\{(subfigure|algorithm\*?|table\*?)\}.*?\\end\{\1\}', block, re.DOTALL)]
        out, last, current, waiting = [], 0, None, []
        for m in re.finditer(r'\\caption(?:of\{figure\}|(\*?))(?:\[[^\]]*\])?\{|\\label\{([^}]+)\}', block):
            if any(a <= m.start() < b for a, b in nested):
                continue
            if m.group(2):
                if current:
                    labels[m.group(2)] = current
                else:
                    waiting.append(m.group(2))
            elif not m.group(1):
                count[0] += 1
                current = str(count[0])
                labels.update((w, current) for w in waiting)
                waiting = []
                head = '\\caption{' if 'captionof' in m.group(0) else m.group(0)   # pandoc drops \captionof
                out += [block[last:m.start()], head, f'Figure {current}. ']
                last = m.end()
        return ''.join(out) + block[last:]

    return re.sub(r'\\begin\{figure(\*?)\}.*?\\end\{figure\1\}', _number, content, flags=re.DOTALL), labels


def _resolve_figure_refs(content, fig_labels):
    """Replace \\cref/\\Cref/\\autoref to figures with "Figure N" / "Figures N and M"."""
    def _sub(m):
        nums = [fig_labels.get(k.strip()) for k in m.group(1).split(',')]
        if not all(nums):
            return m.group(0)
        if len(nums) == 1:
            return f'Figure {nums[0]}'
        return f'Figures {", ".join(nums[:-1])} and {nums[-1]}'
    return re.sub(r'\\(?:[cC]ref|[aA]utoref)\{([^}]+)\}', _sub, content)


def _resolve_toggles(content):
    """Replace \\iftoggle{name}{a}{b} with the branch set by the paper's \\toggletrue/\\togglefalse."""
    state = {m.group(2): m.group(1) == 'true'
             for m in re.finditer(r'^[^%\n]*\\toggle(true|false)\{(\w+)\}', content, re.MULTILINE)}
    return re.sub(r'\\iftoggle\{(\w+)\}\{([^{}]*)\}\{([^{}]*)\}',
                  lambda m: m.group(2) if state.get(m.group(1)) else m.group(3), content)


def _unwrap_subfigures(tex):
    """Commands pandoc drops together with the images in them -> their content: \\subfigure[..]{body} and
    \\subfloat[..]{body} (the old subfigure/subfig packages), \\scalebox{f}{body} and
    \\resizebox{w}{h}{body} (only the size changes). The subfigure environment is left to pandoc."""
    pattern = re.compile(r'\\(?:sub(?:figure|float)(?![a-zA-Z])\s*(?:\[[^\]]*\])?|scalebox\s*\{[^{}]*\}(?:\s*\[[^\]]*\])?|'
                         r'resizebox\*?\s*\{[^{}]*\}\s*\{[^{}]*\})\s*(?=\{)')
    pos = 0
    while m := pattern.search(tex, pos):
        end = _braced_end(tex, m.end())
        if end < 0:
            break
        tex = tex[:m.start()] + tex[m.end() + 1:end - 1] + tex[end:]
        pos = m.start()
    return tex


def _ieee_commands(tex):
    """IEEE template (IEEEtran) commands pandoc doesn't know, as plain LaTeX: \\IEEEraisesectionheading{x}
    -> x (pandoc drops the \\section in it), \\IEEEPARstart{T}{he} -> The, \\appendices -> \\appendix,
    \\ifCLASSOPTIONcompsoc a \\else b \\fi -> the branch the \\documentclass options choose (otherwise
    both stay, e.g. 'Acknowledgments' twice), and a line break in the \\title -> a space."""
    if 'IEEE' not in tex and '\\ifCLASSOPTION' not in tex:
        return tex
    options = {o.strip() for o in (re.search(r'\\documentclass\[([^\]]*)\]', tex) or ['', ''])[1].split(',')}
    tex = re.sub(r'\\ifCLASSOPTION(\w+)(.*?)(?:\\else\b(.*?))?\\fi\b',
                 lambda m: m.group(2) if m.group(1) in options else (m.group(3) or ''), tex, flags=re.S)
    tex = re.sub(r'\\IEEEPARstart\{([^{}]*)\}\{([^{}]*)\}', r'\1\2', tex)
    tex = re.sub(r'\\appendices\b', r'\\appendix', tex)
    pattern = re.compile(r'\\IEEEraisesectionheading\s*(?=\{)')
    while m := pattern.search(tex):
        end = _braced_end(tex, m.end())
        if end < 0:
            break
        tex = tex[:m.start()] + tex[m.end() + 1:end - 1] + tex[end:]
    if t := re.search(r'\\title\s*(?=\{)', tex):
        end = _braced_end(tex, t.end())
        if end > 0:
            tex = tex[:t.end()] + re.sub(r'\s*\\\\\s*', ' ', tex[t.end():end]) + tex[end:]
    return tex


_ALGORITHMS = {}   # placeholder -> markdown of an algorithm block (_algorithms), put back after pandoc

_ALGO_OPEN = {'while': ('while', 'do'), 'for': ('for', 'do'), 'forall': ('for all', 'do'), 'if': ('if', 'then'),
              'loop': ('loop', ''), 'repeat': ('repeat', ''), 'procedure': ('procedure', ''), 'function': ('function', '')}
_ALGO_MID = {'elsif': ('else if', 'then'), 'elseif': ('else if', 'then'), 'else': ('else', '')}
_ALGO_CLOSE = {'endwhile': 'end while', 'endfor': 'end for', 'endif': 'end if', 'endloop': 'end loop',
               'until': 'until', 'endprocedure': 'end procedure', 'endfunction': 'end function'}


def _algo_text(t):
    """LaTeX text in an algorithm line as markdown (math stays as it is)."""
    t = re.sub(r'\\label\{[^}]*\}|\\(?:small|footnotesize|scriptsize)\b|\\fontsize\{[^}]*\}\{[^}]*\}\\selectfont', '', t)
    t = re.sub(r'\\(?:textbf|mathbf)\{([^{}]*)\}', r'**\1**', t)
    t = re.sub(r'\\(?:emph|textit)\{([^{}]*)\}', r'*\1*', t)
    t = re.sub(r'\\texttt\{([^{}]*)\}|\{\\tt\s+([^{}]*)\}', lambda m: f'`{m.group(1) or m.group(2)}`', t)
    return re.sub(r'\s+', ' ', t.replace('~', ' ')).strip()


def _algorithms(tex):
    """algorithm floats with algorithmic/algpseudocode steps (which pandoc can't read: it glues them into
    one quoted line) -> a placeholder, and the markdown for it in _ALGORITHMS: '**Algorithm N.** caption',
    **Input:**/**Output:**, then each step as a list item with its line number (when the paper numbers
    them) and **while … do**, **if … then**, **end while**… in bold, nested by depth."""
    _ALGORITHMS.clear()
    count = [0]
    def steps(body, numbered):
        out, depth, n = [], 0, 0
        cmd = re.compile(r'\\(?i:(state|statex|require|ensure|return|comment|print|' + '|'.join(
            list(_ALGO_OPEN) + list(_ALGO_MID) + list(_ALGO_CLOSE)) + r'))\b\s*')
        pieces = list(cmd.finditer(body))
        for k, m in enumerate(pieces):
            name = m.group(1).lower()
            rest = body[m.end():pieces[k + 1].start() if k + 1 < len(pieces) else len(body)]
            arg = ''
            if rest.startswith('{'):
                end = _braced_end(rest, 0)
                if end > 0:
                    arg, rest = rest[1:end - 1], rest[end:]
            if name in ('procedure', 'function') and rest.lstrip().startswith('{'):   # \Procedure{name}{args}
                r = rest.lstrip(); end = _braced_end(r, 0)
                arg, rest = f'{arg}({r[1:end - 1]})', r[end:]
            text = _algo_text(' '.join(x for x in (arg, rest) if x.strip()))
            if name in ('require', 'ensure'):
                out.append(f'**{"Input" if name == "require" else "Output"}:** {text}')
                continue
            if name in _ALGO_CLOSE:
                depth = max(0, depth - 1)
                line = f'**{_ALGO_CLOSE[name]}**' + (f' {text}' if name == 'until' and text else '')
            elif name in _ALGO_MID:
                word, then = _ALGO_MID[name]
                line = f'**{word}**' + (f' {_algo_text(arg)} **{then}**' if then else '')
                if rest.strip():
                    line += ' ' + _algo_text(rest)
                depth = max(0, depth - 1)
            elif name in _ALGO_OPEN:
                word, do = _ALGO_OPEN[name]
                cond = _algo_text(arg)
                line = f'**{word}**' + (f' {cond}' if cond else '') + (f' **{do}**' if do else '')
                if rest.strip():
                    line += ' ' + _algo_text(rest)
            elif name == 'return':
                line = f'**return** {text}'
            elif name == 'comment':   # a side note on the step before it
                if out and out[-1].lstrip().startswith('- '):
                    out[-1] += f' *▷ {text}*'
                    continue
                line = f'*▷ {text}*'
            else:
                line = text
            if not line:
                continue
            if numbered and name != 'statex':
                n += 1
                line = f'`{n}` {line}'
            out.append(('    ' * depth) + '- ' + line)
            if name in _ALGO_OPEN or name in _ALGO_MID:   # the steps after it are one level deeper
                depth += 1
        return out
    def fix(m):
        block = m.group(0)
        algo = re.search(r'\\begin\{algorithmic\}(\[[^\]]*\])?(.*?)\\end\{algorithmic\}', block, re.S)
        caption, raw_caption = '', ''
        if c := re.search(r'\\caption(?:\[[^\]]*\])?(?=\{)', block):
            end = _braced_end(block, c.end())
            if end > 0:
                raw_caption = block[c.end() + 1:end - 1]
                caption = _algo_text(raw_caption)
                block = block[:c.start()] + block[end:]
        if not algo:
            if not block.startswith('\\begin{algorithm'):
                return m.group(0)
            # steps written as a list or text (often in a framed box, which pandoc drops with them):
            # the content for pandoc, without the frame, with the caption under it
            count[0] += 1
            inner = re.sub(r'^\\begin\{algorithm\*?\}(?:\[[^\]]*\])?|\\end\{algorithm\*?\}$', '', block.strip())
            inner = re.sub(r'\\(?:begin|end)\{minipage\}(?:\[[^\]]*\])?(?:\{[^{}]*\})?|\\label\{[^}]*\}|\\vskip\s*-?[\d.]+\w+', '', inner)
            inner = re.sub(r'\\(?:fbox|framebox|boxed)\s*(?=\{)', '', inner)
            return f'\n\n{inner}\n\n\\textbf{{Algorithm {count[0]}.}} {raw_caption}\n\n'
        count[0] += 1
        lines = steps(algo.group(2), bool(algo.group(1)))
        head = [f'**Algorithm {count[0]}.**' + (f' {caption}' if caption else '')]
        body = [l for l in lines if l.startswith('**')] + [''] + [l for l in lines if not l.startswith('**')]
        key = f'DEFUDDLEALGORITHM{count[0]}X'
        _ALGORITHMS[key] = '\n'.join(head + [''] + body).strip()
        return f'\n\n{key}\n\n'
    tex = re.sub(r'\\begin\{algorithm\*?\}.*?\\end\{algorithm\*?\}', fix, tex, flags=re.S)
    return re.sub(r'\\begin\{algorithmic\}.*?\\end\{algorithmic\}', fix, tex, flags=re.S)   # outside a float


def _alltt(tex):
    """alltt (code with LaTeX commands in it, e.g. bold keywords) -> lstlisting: the commands' text kept,
    escaped characters plain, so the code becomes a fenced code block like any listing (C when its
    lines end in ';', else text)."""
    def plain(m):
        code = m.group(1)
        for _ in range(3):           # nested \textbf{\emph{…}}
            code = re.sub(r'\\(?:textbf|textit|texttt|textrm|textsf|emph|underline|mbox|text|textcolor\{[^{}]*\})'
                          r'\{((?:[^{}]|\\[{}])*)\}', r'\1', code)
        code = re.sub(r'\$\\(gg|ll|ge|le|neq)\$', lambda e: {'gg': '>>', 'll': '<<', 'ge': '>=', 'le': '<=', 'neq': '!='}[e.group(1)], code)
        code = re.sub(r'\\textbackslash(?:\{\})?', '\\\\', code)
        code = re.sub(r'\\(?:textasciitilde|~)(?:\{\})?', '~', code)
        code = re.sub(r'\\\^(?:\{\})?', '^', code)
        code = re.sub(r'\\([{}_%&#$])', r'\1', code)
        code = re.sub(r'^\s*\\(?:small|footnotesize|scriptsize|normalsize)\s*$\n?', '', code, flags=re.M)
        language = 'c' if re.search(r';\s*$', code, re.M) else 'text'
        return f'\\begin{{lstlisting}}[language={language}]' + code + '\\end{lstlisting}'
    return re.sub(r'\\begin\{alltt\}(.*?)\\end\{alltt\}', plain, tex, flags=re.S)


def _listing_figures(tex):
    """A figure that holds program code (lstlisting, \\lstinputlisting, verbatim, minted) or a table and
    no image -> the code or table with its caption after it as a paragraph, '**Figure N.** caption':
    pandoc writes them inside a figure as HTML, which the figure clean-up can't keep. A one-cell table
    around code (\\begin{tabular}{c}) goes too. (A table drawn as a diagram is cut from the PDF first.)"""
    def fix(m):
        body = m.group(2)
        code = re.search(r'\\begin\{(?:lstlisting|verbatim|minted)\}|\\lstinputlisting', body)
        if '\\includegraphics' in body or not (code or '\\begin{tabular' in body):
            return m.group(0)
        caption = ''
        if c := re.search(r'\\caption(?:\[[^\]]*\])?(?=\{)', body):
            end = _braced_end(body, c.end())
            if end > 0:
                caption = body[c.end() + 1:end - 1].strip()
                body = body[:c.start()] + body[end:]
        body = re.sub(r'\\label\{[^}]*\}|\\(?:begin|end)\{minipage\}(?:\[[^\]]*\])?(?:\{[^{}]*\})?', '', body)
        if code:
            body = re.sub(r'\\begin\{tabular\}\{[^}]*\}|\\end\{tabular\}', '', body)
        caption = re.sub(r'^Figure (\d+)\.\s*', r'\\textbf{Figure \1.} ', caption)
        return body + (f'\n\n{caption}\n\n' if caption else '')
    return re.sub(r'\\begin\{figure(\*?)\}(?:\[[^\]]*\])?(.*?)\\end\{figure\1\}', fix, tex, flags=re.S)


def _preprocess_latex(content):
    """Preprocess LaTeX so pandoc can parse it without choking."""
    content = _algorithms(_listing_figures(_alltt(_unwrap_subfigures(_ieee_commands(content)))))
    # Size and alignment environments only change the look; pandoc makes nested ::: blocks of them,
    # which hide what is inside (a table, the bibliography) from the clean-up after it
    content = re.sub(r'\\(?:begin|end)\{(?:tiny|scriptsize|footnotesize|small|normalsize|large|Large|LARGE|huge|Huge|'
                     r'center|flushleft|flushright)\}', '', content)
    # Expand simple \newcommand macros so structural commands like \begin/\end
    # are visible to _collect_labels even when wrapped in paper-specific shorthands.
    content = _expand_simple_macros(content)
    content = _resolve_toggles(content)
    # Strip optional spacing args from \\ line breaks in math: \\[6pt] → \\
    content = re.sub(r'\\\\(\[\s*-?[\d.]+\s*(?:pt|em|ex|cm|mm|in|bp|pc|sp)\s*\])', r'\\\\', content)   # also \\[-0.3cm]
    # Strip \iffalse...\fi blocks (commented-out code)
    content = re.sub(r'\\iffalse\b.*?\\fi\b', '', content, flags=re.DOTALL)
    # tcolorbox definitions (#1 in their options stops pandoc); the boxes then pass as plain environments
    for m in reversed(list(re.finditer(r'\\(?:(?:re)?newtcb\w*|(?:re)?newtcolorbox|(?:New|Renew|Declare|Provide)T(?:ColorBox|CB\w*)|tcbset)\b', content))):
        i = m.end()
        while True:
            rest = content[i:].lstrip()
            i = len(content) - len(rest)
            if rest.startswith('['):
                i = _bracket_end(content, i)
            elif rest.startswith('{'):
                end = _braced_end(content, i)
                i = end
                if m.group(0) == '\\tcbset' or not re.match(r'\s*[\[{]', content[i:]):
                    break
            else:
                break
            if i < 0:
                break
        if i > 0:
            content = content[:m.start()] + content[i:]
    # Strip \newtheorem declarations so pandoc does not add its own sequential
    # numbering before our injected \textbf{N} markers.  Counter information is
    # parsed from the *raw* source (before this step) in latex_to_markdown.
    content = re.sub(
        r'\\newtheorem\{[^}]+\}(?:\[[^\]]*\])?(?:\{[^}]*\})?(?:\[[^\]]*\])?[^\n]*\n?',
        '', content)
    # Map shorthand theorem environments to pandoc-known equivalents
    for short, full in _THEOREM_ENV_MAP.items():
        content = re.sub(
            r'\\begin\{' + re.escape(short) + r'\}(\[[^\]]*\])?(\{[^}]*\})*',
            r'\\begin{' + full + r'}', content)
        content = re.sub(r'\\end\{' + re.escape(short) + r'\}',
                         r'\\end{' + full + r'}', content)
    # Replace remaining unknown environments with \begin{quote}/\end{quote}
    used = set(re.findall(r'\\begin\{(\w+\*?)\}', content))
    for env in used - _PANDOC_KNOWN_ENVS:
        content = re.sub(
            r'\\begin\{' + re.escape(env) + r'\}(\[[^\]]*\])?(\{[^}]*\})*',
            r'\\begin{quote}', content)
        content = re.sub(r'\\end\{' + re.escape(env) + r'\}', r'\\end{quote}', content)
    return content

def _run_pandoc(pre_path, out_path, cwd, fmt='latex'):
    """Run pandoc -f {fmt} -t markdown. Returns True on success."""
    try:
        result = subprocess.run(
            ['pandoc', '-f', fmt, '-t', 'markdown', '--wrap=none', f'--resource-path={cwd}', '-o', out_path, pre_path],
            capture_output=True, cwd=cwd, timeout=60
        )
    except subprocess.TimeoutExpired:
        print(f'pandoc ({fmt}) timed out.', file=sys.stderr)
        return False
    return result.returncode == 0 and os.path.exists(out_path)

_NUMBERED_THEOREM_ENVS = {
    'theorem', 'lemma', 'corollary', 'proposition', 'conjecture',
    'definition', 'remark', 'example',
}
_NUMBERED_EQ_ENVS = {
    'equation', 'align', 'gather', 'multline', 'eqnarray', 'flalign', 'alignat',
}

def _parse_newtheorem(content):
    """Parse \\newtheorem declarations; return (env_counter, counter_within) dicts."""
    env_counter    = {}   # canonical_env -> counter_name
    counter_within = {}   # counter_name  -> 'section' | None
    for m in re.finditer(
            r'\\newtheorem\{(\w+)\}(?:\[(\w+)\])?\{[^}]*\}(?:\[(\w+)\])?', content):
        env, shared, within = m.group(1), m.group(2), m.group(3)
        canonical = _THEOREM_ENV_MAP.get(env, env)
        if shared:
            env_counter[canonical] = _THEOREM_ENV_MAP.get(shared, shared)
        else:
            env_counter[canonical] = canonical
            counter_within[canonical] = within
    for env in _NUMBERED_THEOREM_ENVS:
        if env not in env_counter:
            env_counter[env] = env
            counter_within.setdefault(env, 'section')
    return env_counter, counter_within


def _sec_number(sec, level, appendix):
    """A section number as LaTeX prints it: 2.1, or after \\appendix A, A.1."""
    parts = [str(n) for n in sec[:level + 1]]
    if appendix and sec[0]:
        parts[0] = chr(64 + sec[0]) if sec[0] <= 26 else parts[0]
    return '.'.join(parts)


_APPENDIX_START = re.compile(r'^[ \t]*\\appendi(?:x|ces)\b')


def _collect_labels(content, nt_data=None):
    """Scan preprocessed LaTeX and return {label: number_string}.

    Processes \\newtheorem declarations, section/theorem/equation counters.
    Labels are collected unconditionally after each line's counter updates so
    they are correctly associated even when \\label appears inside nested envs
    (e.g. \\label inside \\begin{bmatrix} inside \\begin{equation}).

    nt_data: optional (env_counter, counter_within) tuple from _parse_newtheorem
    called on the raw (pre-preprocessed) source.  If omitted, parsed from content.
    """
    env_counter, counter_within = nt_data if nt_data else _parse_newtheorem(content)
    sec       = [0, 0, 0]
    thm_cnt   = {}
    eq_cnt    = [0]
    labels    = {}
    env_stack = []  # list of (canonical_env_name, number_string)

    appendix = False
    for line in content.split('\n'):
        if _APPENDIX_START.match(line):   # sections are lettered from here: A, A.1
            appendix, sec[:] = True, [0, 0, 0]
        # ── Section commands ─────────────────────────────────────────────────
        sec_level = None
        for level, cmd in enumerate(['section', 'subsection', 'subsubsection']):
            m_sec = re.search(r'\\' + cmd + r'(?!\w)(\*?)\s*\{', line)
            if m_sec:
                if not m_sec.group(1):
                    sec[level] += 1
                    for j in range(level + 1, 3):
                        sec[j] = 0
                    for c, w in counter_within.items():
                        if w == 'section':
                            thm_cnt[c] = 0
                    eq_cnt[0] = 0
                    sec_level = level
                break

        # ── \begin{env}: push numbered envs onto stack ───────────────────────
        bm = re.search(r'\\begin\{(\w+\*?)\}', line)
        if bm:
            raw_env   = bm.group(1)
            starred   = raw_env.endswith('*')
            base_env  = raw_env.rstrip('*')
            canonical = _THEOREM_ENV_MAP.get(base_env, base_env)
            if not starred and canonical in env_counter:
                ctr = env_counter[canonical]
                thm_cnt[ctr] = thm_cnt.get(ctr, 0) + 1
                n = (f'{sec[0]}.{thm_cnt[ctr]}'
                     if counter_within.get(ctr) == 'section' and sec[0]
                     else str(thm_cnt.get(ctr, 1)))
                env_stack.append((canonical, n))
            elif not starred and base_env in _NUMBERED_EQ_ENVS:
                eq_cnt[0] += 1
                n = f'{sec[0]}.{eq_cnt[0]}' if sec[0] else str(eq_cnt[0])
                env_stack.append(('__eq__', n))

        # ── Collect labels — unconditional, after all counter updates ────────
        # This correctly handles \label inside nested envs (e.g. bmatrix inside
        # equation) because the enclosing numbered env is already on the stack.
        if '\\label' in line:
            if env_stack:
                ctx_num = env_stack[-1][1]
            elif sec_level is not None:
                ctx_num = _sec_number(sec, sec_level, appendix)
            else:
                ctx_num = None
            if ctx_num:
                for lm in re.finditer(r'\\label\{([^}]+)\}', line):
                    labels.setdefault(lm.group(1), ctx_num)

        # ── \end{env}: pop stack ─────────────────────────────────────────────
        em = re.search(r'\\end\{(\w+\*?)\}', line)
        if em and env_stack:
            canonical = _THEOREM_ENV_MAP.get(em.group(1).rstrip('*'),
                                              em.group(1).rstrip('*'))
            if env_stack[-1][0] in (canonical, '__eq__'):
                env_stack.pop()

    return labels


def _inject_ref_numbers(content, labels, nt_data=None):
    """Replace \\ref{}/\\eqref{} with resolved numbers, inject theorem/section
    numbers into the LaTeX source so pandoc preserves them in its output.

    Theorem numbers: injects \\textbf{N} on the line after \\begin{env} —
    pandoc emits this as **N** inside the ::: fenced div, which
    _fenced_div_to_bold then extracts as the theorem label number.
    (No brackets: pandoc escapes [ and ] → \\[ \\] which breaks matching.)

    Section numbers: prefixes \\section{title} → \\section{N. title}.

    nt_data: optional (env_counter, counter_within) from _parse_newtheorem on
    raw source (before \\newtheorem stripping).  Needed for counter-sharing info.
    """
    if not labels:
        return content

    def _sub_ref(m):
        n = labels.get(m.group(1))
        return n if n else m.group(0)

    def _sub_eqref(m):
        n = labels.get(m.group(1))
        return f'({n})' if n else m.group(0)

    content = re.sub(r'\\eqref\{([^}]+)\}', _sub_eqref, content)
    content = re.sub(r'\\ref\{([^}]+)\}',   _sub_ref,   content)

    # Second pass: inject theorem numbers and section numbers
    env_counter, counter_within = nt_data if nt_data else _parse_newtheorem(content)
    sec     = [0, 0, 0]
    thm_cnt = {}
    eq_cnt  = [0]

    out_lines = []
    appendix = False
    for line in content.split('\n'):
        if _APPENDIX_START.match(line):   # sections are lettered from here: A, A.1
            appendix, sec[:] = True, [0, 0, 0]
        # ── Section: inject number into title ────────────────────────────────
        sec_injected = False
        for level, cmd in enumerate(['section', 'subsection', 'subsubsection']):
            m_sec = re.search(r'\\' + cmd + r'(?!\w)(\*?)\s*\{', line)
            if m_sec:
                if not m_sec.group(1):
                    sec[level] += 1
                    for j in range(level + 1, 3):
                        sec[j] = 0
                    for c, w in counter_within.items():
                        if w == 'section':
                            thm_cnt[c] = 0
                    eq_cnt[0] = 0
                    n = _sec_number(sec, level, appendix)
                    # Insert number at start of the section title argument
                    insert_pos = m_sec.end()  # position right after '{'
                    line = line[:insert_pos] + n + '. ' + line[insert_pos:]
                    sec_injected = True
                break

        # ── \begin{env}: inject \textbf{[N]} marker ──────────────────────────
        bm = re.search(r'\\begin\{(\w+\*?)\}', line)
        if bm and not sec_injected:
            raw_env   = bm.group(1)
            starred   = raw_env.endswith('*')
            base_env  = raw_env.rstrip('*')
            canonical = _THEOREM_ENV_MAP.get(base_env, base_env)
            if not starred and canonical in env_counter:
                ctr = env_counter[canonical]
                thm_cnt[ctr] = thm_cnt.get(ctr, 0) + 1
                n = (f'{sec[0]}.{thm_cnt[ctr]}'
                     if counter_within.get(ctr) == 'section' and sec[0]
                     else str(thm_cnt.get(ctr, 1)))
                out_lines.append(line)
                # \textbf{N} survives pandoc as **N** — detected by _fenced_div_to_bold
                # (no brackets: pandoc escapes [ and ] → \[ \] which breaks matching)
                out_lines.append(r'\textbf{' + n + r'}')
                continue

        out_lines.append(line)

    return '\n'.join(out_lines)


_FIGURE_LABELS = {}   # figure file as the LaTeX names it -> the text in it (figure_labels), for the note


def _clean_label(text):
    """A label from a .pstex_t \\put: its text without the font and colour commands around it."""
    text = re.sub(r'\\(?:SetFigFont\{[^}]*\}\{[^}]*\}\{[^}]*\}\{[^}]*\}\{[^}]*\}|color\[[^\]]*\]\{[^}]*\}|smash|makebox'
                  r'(?:\([^)]*\))?(?:\[[^\]]*\])?)', '', text)
    maths = re.findall(r'\$[^$]+\$', text)
    if maths:                  # the label is its formula; braces around it belonged to the font commands
        return ' '.join(maths)
    return re.sub(r'\s+', ' ', text.replace('{', '').replace('}', '')).strip(' %')


def _pstex_layout(pstex):
    """An xfig figure's labels with where they are, as lines: the points along its horizontal axis
    left to right (the axis: a label at the far left, such as the origin 0, and one at the far right,
    such as the variable y, at one height; labels close to that height lie on it), then the other
    labels with their place (top right, middle…). From the \\put positions in the .pstex_t."""
    pic = re.findall(r'\\begin\{picture\}\((\d+),(\d+)\)\((-?\d+),(-?\d+)\)', pstex)
    if not pic:
        return []
    w, h, x0, y0 = map(int, pic[-1])
    items = []
    for x, y, body in re.findall(r'\\put\((-?\d+),(-?\d+)\)\{(.*?)\}%?\s*(?=\\put|%|\\end\{picture\}|$)', pstex, re.S):
        label = _clean_label(body)
        if label and w and h:
            items.append(((int(x) - x0) / w, (int(y) - y0) / h, label))
    if not items:
        return []
    axis = next((ly for lx, ly, _ in items if lx <= 0.05
                 for rx, ry, _ in items if rx >= 0.9 and abs(ry - ly) <= 0.05), None)
    on_axis = sorted((it for it in items if axis is not None and abs(it[1] - axis) <= 0.15), key=lambda it: it[0])
    def place(x, y):
        v = 'bottom' if y < 1 / 3 else 'top' if y > 2 / 3 else 'middle'
        u = 'left' if x < 1 / 3 else 'right' if x > 2 / 3 else ''
        return f'{v} {u}'.strip() if u or v != 'middle' else 'centre'
    rest = [f'{l} ({place(x, y)})' for x, y, l in items if (x, y, l) not in on_axis
            and not re.fullmatch(r'\$?-?[\d.]+\$?', l)]
    lines = ['Along the horizontal axis, left to right: ' + ' · '.join(l for _, _, l in on_axis)] if len(on_axis) >= 3 else []
    if rest:
        lines.append(('Elsewhere: ' if lines else '') + ' · '.join(rest))
    if not lines:   # no axis found: every label with its place
        lines = [' · '.join(f'{l} ({place(x, y)})' for x, y, l in items if not re.fullmatch(r'\$?-?[\d.]+\$?', l))]
    return [l for l in lines if l]


def figure_labels(path, pstex=None):
    """The text in a figure as lines, for readers that can't see it (Claude, search): the LaTeX labels of
    an xfig figure (its .pstex_t) with where they are (_pstex_layout), else the text of an EPS/PS/PDF
    figure on one line, without its axis numbers (pdftotext, else Ghostscript with a stricter filter).
    [] for bitmaps or when nothing usable is found."""
    if pstex:
        return _pstex_layout(pstex)
    gs = shutil.which('gs') or shutil.which('gswin64c')
    if not re.search(r'\.(?:e?ps|pdf)$', path or '', re.I):
        return []
    number = re.compile(r'[-−+\d.\s,()%]+')
    labels = []
    if shutil.which('pdftotext') and (path.lower().endswith('.pdf') or gs):
        # pdftotext reads by position, so a symbol set a little higher or lower (≈, ±, Greek) stays in its
        # line and rotated text comes out whole; an EPS/PS figure goes to PDF first
        with tempfile.TemporaryDirectory() as tmp:
            pdf = path
            if not path.lower().endswith('.pdf'):
                pdf = os.path.join(tmp, 'figure.pdf')
                if subprocess.run([gs, '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-dEPSCrop', '-sDEVICE=pdfwrite',
                                   f'-sOutputFile={pdf}', path], capture_output=True).returncode:
                    return []
            try:
                text = subprocess.run(['pdftotext', pdf, '-'], capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
            except (OSError, subprocess.SubprocessError):
                return []
        labels = [l.strip() for l in text.splitlines() if l.strip() and not number.fullmatch(l.strip())]
    elif gs:
        # Ghostscript alone reads line by line by height: keep only what reads well (legends, labels and
        # values of six characters or more, or with a word or an '='), not the loose letters and signs
        # that rotated or raised text breaks into
        try:
            text = subprocess.run([gs, '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-sDEVICE=txtwrite', '-sOutputFile=-', path],
                                  capture_output=True, timeout=60).stdout.decode('utf-8', 'replace')
        except (OSError, subprocess.SubprocessError):
            return []
        labels = [t.strip() for line in text.splitlines() for t in re.split(r'\s{2,}', line)
                  if (re.search(r'[A-Za-z\u0370-\u03ff]{3,}|\S\s*=\s*\S', t) or len(t.strip()) >= 6)
                  and not number.fullmatch(t.strip())]
    labels = list(dict.fromkeys(labels))
    return [' · '.join(labels)] if labels else []


def figure_text_callout(labels):
    """The text in a figure as a callout under it: one line as a normal callout, more as a folded one.
    labels: [(sub-figure label or '', [lines])]."""
    lines = [(f'{name}: ' if name else '') + line for name, figure in labels for line in figure]
    if not lines:
        return ''
    if len(lines) == 1 and len(lines[0]) <= 160:
        return f'> [!info] Text in the figure (for AI)\n> {lines[0]}'
    return '> [!info]- Text in the figure (for AI)\n' + '\n'.join(f'> {l}' for l in lines)


def figure_data_callout(lines):
    """The data of a plot (_pgfplots_data) as a folded callout under the figure."""
    if not lines:
        return ''
    return '> [!info]- Data in the figure (for AI)\n' + '\n'.join(f'> {l}'.rstrip() for l in lines)


def _render_pstex(name, source_dir, macros=''):
    """An xfig figure exported for LaTeX (X.pstex_t: the labels as LaTeX over the drawing X.ps) as a PNG
    in source_dir, the labels typeset: Ghostscript turns the drawing into a PDF, Tectonic typesets the
    figure, the PDF is rendered (_rasterize). Without Tectonic only the drawing, unlabelled. Returns the
    PNG's file name, or None."""
    gs = shutil.which('gs') or shutil.which('gswin64c')
    base = os.path.splitext(name)[0]
    try:
        with open(os.path.join(source_dir, name), encoding='utf-8', errors='replace') as f:
            pstex = f.read()
    except OSError:
        return None
    out = os.path.join(source_dir, f'{base}-pstex.png')
    drawings = re.findall(r'\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}', pstex)
    with tempfile.TemporaryDirectory() as tmp:
        for d in drawings:
            src = next((os.path.join(source_dir, d + e) for e in ('', '.ps', '.eps', '.pdf')
                        if os.path.isfile(os.path.join(source_dir, d + e))), None)
            if not src:
                return None
            if src.endswith('.pdf'):
                shutil.copy(src, os.path.join(tmp, os.path.basename(src)))
                continue
            if not gs:
                return None
            pdf = os.path.splitext(os.path.basename(src))[0] + '.pdf'
            if subprocess.run([gs, '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-dEPSCrop', '-sDEVICE=pdfwrite',
                               f'-sOutputFile={os.path.join(tmp, pdf)}', src], capture_output=True).returncode:
                return None
            pstex = pstex.replace('{' + d + '}', '{' + pdf + '}')
        if shutil.which('tectonic'):
            with open(os.path.join(tmp, 'figure.pstex_t'), 'w', encoding='utf-8') as f:
                f.write(pstex)
            for extra in ('', macros):          # the paper's own macros only when the labels need them
                doc = ('\\documentclass[border=2pt]{standalone}\n\\usepackage{graphicx,color,amsmath,amssymb}\n'
                       + extra + '\n\\begin{document}\n\\input{figure.pstex_t}\n\\end{document}\n')
                with open(os.path.join(tmp, 'figure.tex'), 'w', encoding='utf-8') as f:
                    f.write(doc)
                try:
                    r = subprocess.run(['tectonic', '-X', 'compile', 'figure.tex'], cwd=tmp, capture_output=True, timeout=600)
                except subprocess.TimeoutExpired:
                    break
                if r.returncode == 0 and _rasterize(os.path.join(tmp, 'figure.pdf'), 'pdf', out):
                    _FIGURE_LABELS[os.path.basename(out)] = figure_labels(out, pstex)
                    return os.path.basename(out)
                if not macros:
                    break
        print(f'WARNING: the labels of figure {base} were not typeset (' + ('Tectonic failed' if shutil.which('tectonic')
              else 'needs Tectonic: brew install tectonic') + '); the drawing is shown without them.', file=sys.stderr)
        pdfs = [f for f in os.listdir(tmp) if f.endswith('.pdf') and f != 'figure.pdf']
        if pdfs and _rasterize(os.path.join(tmp, pdfs[0]), 'pdf', out):
            _FIGURE_LABELS[os.path.basename(out)] = figure_labels(out, pstex)
            return os.path.basename(out)
    return None


def _render_pstex_figures(tex, source_dir):
    """\\input{X.pstex_t} (xfig figures with LaTeX labels, which pandoc drops) -> \\includegraphics of the
    figure rendered as a PNG (_render_pstex)."""
    if '.pstex_t' not in tex:
        return tex
    preamble = tex.split('\\begin{document}', 1)[0]
    macros = '\n'.join(l for l in preamble.splitlines()
                        if re.match(r'\s*\\(?:(?:re)?newcommand|DeclareMathOperator|def\\)', l))
    def sub(m):
        png = _render_pstex(m.group(2).strip(), source_dir, macros)
        return m.group(1) + (f'\\includegraphics{{{png}}}' if png else m.group(0)[len(m.group(1)):])
    return re.sub(r'^([^%\n]*)\\input\{([^}]+\.pstex_t)\}', sub, tex, flags=re.MULTILINE)


# ─── Figures drawn in LaTeX ───────────────────────────────────────────────────
# A figure drawn in the source (TikZ, pgfplots, PSTricks, picture, xymatrix, an xfig .pstex_t) has
# no image file and pandoc drops it. It is cut from the paper's PDF instead: the drawings above its
# caption, as a small PDF that becomes a PNG like any PDF figure. Its text for the AI comes from the
# source where that knows it better (xfig labels, pgfplots data), else from the cut-out PDF.

_FIGURE_DATA = {}   # rendered figure file -> lines of its "Data in the figure" callout (pgfplots)
_DRAWN = re.compile(r'\\begin\{(tikzpicture|pspicture|picture)\}|\\xymatrix\s*\{|\\input\{[^}]+\.pstex_t\}')
# A figure of code or an algorithm stays text; any other figure without an image file (also one built
# from a tabular: a diagram of boxes) is looked for in the PDF, which only finds it when there are
# drawings above its caption
_TEXT_FIGURE = re.compile(r'\\begin\{(?:lstlisting|verbatim|Verbatim|alltt|minted|algorithmic|algorithm2e|listing)\}'
                          r'|\\lstinputlisting|\\inputminted|\\verbatiminput')
DATA_ROWS_MAX = 30   # a plot with more points is summed up (count and ranges) instead of tabled

_FIGURE_CROP = r'''
import sys, json, re, collections, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
src, out_dir, numbers = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
doc = pymupdf.open(src)
sizes = collections.Counter()
for page in doc:
    for b in page.get_text('dict')['blocks']:
        for l in b.get('lines', []):
            for sp in l['spans']:
                sizes[round(sp['size'], 1)] += len(sp['text'])
body = sizes.most_common(1)[0][0] if sizes else 10

def region_above(page, cap):
    # the drawings above a caption, with the text between them (sub-captions, labels), up to body text
    W, H = page.rect.width, page.rect.height
    left, right = (0, W) if cap.width > 0.55 * W else ((0, W / 2 + 5) if cap.x1 <= W / 2 + 20 else (W / 2 - 5, W))
    col = right - left
    inside = lambda r: r.y1 <= cap.y0 + 3 and r.x0 >= left - 5 and r.x1 <= right + 5
    margin = lambda r: r.y1 < 0.08 * H or r.y0 > 0.92 * H
    lines = [d for d in page.get_drawings()     # without the rules of a running header or footer
             if not (margin(d['rect']) and d['rect'].height < 2 and d['rect'].width > 0.3 * W)]
    items = [(r, 'drawing') for r in page.cluster_drawings(drawings=lines) if inside(r) and not (r.height < 2 and r.width > 0.5 * W)]
    items += [(pymupdf.Rect(i['bbox']), 'drawing') for i in page.get_image_info() if inside(pymupdf.Rect(i['bbox']))]
    headers = []
    for b in page.get_text('dict')['blocks']:
        r = pymupdf.Rect(b['bbox'])
        if b['type'] != 0 or not inside(r) or r.y1 > cap.y0 - 1:
            continue
        spans = [sp for l in b['lines'] for sp in l['spans'] if sp['text'].strip()]
        size = max(spans, key=lambda sp: len(sp['text']))['size'] if spans else 0
        beside = any(d.y0 < r.y1 - 2 and r.y0 + 2 < d.y1 for d, k in items if k == 'drawing')   # at a drawing's height
        prose = size >= body - 0.3 and not beside
        prose = prose or re.match(r'\s*(?:Figure|Fig\.?|Table)\s*\d+\s*[.:|\u2014\u2013-]',   # another float's caption
                                  ''.join(sp['text'] for sp in spans[:3]), re.I) is not None
        framed = any(d.contains(r) for d, k in items if k == 'drawing')     # text in a drawn box
        if margin(r) and not any(d.intersects(r) for d, k in items if k == 'drawing'):
            headers.append(r)                                              # running header or footer
            continue
        items.append((r, 'body' if prose and not framed else 'text'))
    region = None
    for r, kind in sorted(items, key=lambda it: -it[0].y1):
        if r.y1 < (region.y0 if region else cap.y0) - 30 or kind == 'body':
            break
        region = r if region is None else region | r
    if region is None or not any(k == 'drawing' and r.intersects(region) for r, k in items) or region.height < 10:
        return None
    region = (region + (-3, -3, 3, 3)) & page.rect
    for h in headers:
        if h.y1 < 0.5 * H and h.y1 > region.y0:
            region.y0 = h.y1 + 2             # and the rule under it
    return region

found = {}
for n in numbers:
    pat = re.compile(r'^\s*(?:Figure|Fig\.?)\s*' + str(n) + r'\s*[.:|—–-]', re.I)
    for page in doc:
        caps = [pymupdf.Rect(b[:4]) for b in page.get_text('blocks') if b[6] == 0 and pat.match(b[4])]
        region = next((r for r in (region_above(page, c) for c in caps) if r), None)
        if region:
            break
    if not region:
        continue
    out = pymupdf.open()
    p = out.new_page(width=region.width, height=region.height)
    p.show_pdf_page(p.rect, doc, page.number, clip=region)
    path = f'{out_dir}/drawn-figure-{n}.pdf'
    out.save(path)
    found[n] = path
print(json.dumps(found))
'''


def _split_side_by_side(tex):
    """A figure block holding several figures side by side, each in a minipage with its own caption ->
    one figure block per minipage, so each keeps its image and caption (pandoc keeps only one caption
    per block). Captions of sub-figures, algorithms or tables inside the block don't count."""
    def split(m):
        block, star = m.group(0), m.group(1)
        if len(_figure_numbers(block)) < 2:
            return block
        parts = list(re.finditer(r'\\begin\{minipage\}.*?\\end\{minipage\}', block, re.S))
        if len(parts) < 2 or not all(len(_figure_numbers(p.group(0))) == 1 for p in parts):
            return block
        if len(_figure_numbers(block)) != len(parts):
            return block                                     # a caption outside the minipages too
        head = re.match(r'\\begin\{figure\*?\}(\[[^\]]*\])?', block).group(0)
        inner = lambda p: re.sub(r'^\\begin\{minipage\}(?:\[[^\]]*\])*(?:\{[^{}]*\})?|\\end\{minipage\}$', '', p.group(0))
        return '\n'.join(f'{head}\n\\centering{inner(p)}\n\\end{{figure{star}}}' for p in parts)
    return re.sub(r'\\begin\{figure(\*?)\}.*?\\end\{figure\1\}', split, tex, flags=re.DOTALL)


def _figure_numbers(block):
    """The numbers' places in a figure block: one per top-level \\caption (not in sub-figures, tables
    or algorithms inside it), counted the way _number_figures counts them."""
    nested = [s.span() for s in re.finditer(r'\\begin\{(subfigure|algorithm\*?|table\*?)\}.*?\\end\{\1\}', block, re.DOTALL)]
    return [m for m in re.finditer(r'\\caption(?:of\{figure\}|(\*?))(?:\[[^\]]*\])?\{', block)
            if not m.group(1) and not any(a <= m.start() < b for a, b in nested)]


def _option(opts, key):
    """The value of key=value in a pgfplots option list, braces and outer $…$ kept as LaTeX."""
    m = re.search(r'(?:^|[,\[\s])' + re.escape(key) + r'\s*=\s*', opts)
    if not m:
        return ''
    i = m.end()
    if opts[i:i + 1] == '{':
        end = _braced_end(opts, i)
        return opts[i + 1:end - 1].strip() if end > 0 else ''
    return re.match(r'[^,\]]*', opts[i:]).group(0).strip()


def _bracket_end(text, i):
    """Index just after the [...] group opening at text[i] (nested brackets and braces counted)."""
    depth = 0
    for j in range(i, len(text)):
        if text[j] in '[{':
            depth += 1
        elif text[j] in ']}':
            depth -= 1
            if depth == 0:
                return j + 1
    return -1


def _number(v):
    try:
        return float(v)
    except ValueError:
        return None


def _pgfplots_data(block, source_dir):
    """The data of the pgfplots plots in a figure, as callout lines: axis titles, then the points as a
    table (one column per plot when they share their x values), a formula with its domain, or the
    count and ranges of a long series."""
    lines = []
    for name, value in re.findall(r'\\def\\(\w+)\{([^{}]*)\}', block):     # \def\xmax{7} in the figure
        block = re.sub(r'\\' + name + r'(?![A-Za-z])', lambda _: value, block)
    plain = lambda t: re.sub(r'\\(?:textsc|textbf|textit|emph|text|mathrm)\{([^{}]*)\}', r'\1', t).strip()
    for ax in re.finditer(r'\\begin\{(axis|semilogxaxis|semilogyaxis|loglogaxis)\}', block):
        end = block.find('\\end{' + ax.group(1) + '}', ax.end())
        body = block[ax.end():end if end > 0 else len(block)]
        opts = ''
        if body.lstrip().startswith('['):
            k = body.index('[')
            close = _bracket_end(body, k)
            opts, body = body[k:close], body[close:]
        xlabel, ylabel = _option(opts, 'xlabel'), _option(opts, 'ylabel')
        legend = [l.strip() for l in _option(opts, 'legend entries').split(',') if l.strip()]
        m = re.search(r'\\legend\{', body)
        if m:
            e = _braced_end(body, m.end() - 1)
            legend = [l.strip() for l in body[m.end():e - 1].split(',')]
        plots, i = [], 0
        for p in re.finditer(r'\\addplot3?\+?', body):
            if p.start() < i:
                continue
            j = p.end()
            popts = ''
            while body[j:j + 1].isspace():
                j += 1
            if body[j:j + 1] == '[':
                close = _bracket_end(body, j)
                popts, j = body[j:close], close
            rest = body[j:].lstrip()
            j = len(body) - len(rest)
            name = ''
            entry = re.search(r'\\addlegendentry\{([^}]*)\}', body[j:].split('\\addplot')[0])
            if entry:
                name = entry.group(1).strip()
            if rest.startswith('coordinates'):
                k = rest.index('{')
                e = _braced_end(rest, k)
                pts = re.findall(r'\(\s*([^,()]+?)\s*,\s*([^,()]+?)\s*(?:,[^()]*)?\)', rest[k:e])
                plots.append({'name': name, 'points': pts})
            elif rest.startswith('table'):
                t = rest[5:].lstrip()
                topts = ''
                if t.startswith('['):
                    close = _bracket_end(t, 0)
                    topts, t = t[:close], t[close:].lstrip()
                if t.startswith('{'):
                    e = _braced_end(t, 0)
                    arg = t[1:e - 1].strip()
                    path = os.path.realpath(os.path.join(source_dir, arg))
                    text = arg
                    if '\n' not in arg and path.startswith(os.path.realpath(source_dir) + os.sep) and os.path.isfile(path):
                        with open(path, encoding='utf-8', errors='replace') as f:
                            text = f.read()
                    rows = [re.split(r'[\s,;]+', l.strip()) for l in text.replace('\\\\', '\n').splitlines()
                            if l.strip() and not l.lstrip().startswith(('%', '#'))]
                    head = rows[0] if rows and not all(_number(v) is not None for v in rows[0]) else None
                    rows = rows[1:] if head else rows
                    cols = head or []
                    xi = cols.index(_option(topts, 'x')) if _option(topts, 'x') in cols else 0
                    yi = cols.index(_option(topts, 'y')) if _option(topts, 'y') in cols else 1
                    pts = [(r[xi], r[yi]) for r in rows if len(r) > max(xi, yi)]
                    plots.append({'name': name, 'points': pts})
            elif rest.startswith('{'):
                e = _braced_end(rest, 0)
                dom = lambda key: _option(popts, key) or _option(opts, key)
                plots.append({'name': name, 'formula': rest[1:e - 1].strip(), 'three': p.group(0).startswith('\\addplot3'),
                              'domain': dom('domain'), 'ydomain': dom('y domain')})
            i = j
        if not plots:
            continue
        xlabel, ylabel = plain(xlabel), plain(ylabel)
        for k, p in enumerate(plots):
            p['name'] = plain(p['name'] or (legend[k] if k < len(legend) else f'Plot {k + 1}' if len(plots) > 1 else ''))
        if lines:
            lines.append('')                                # the next plot area in the figure
        if xlabel or ylabel:
            lines.append(' · '.join(x for x in [f'x-axis: {xlabel}' if xlabel else '', f'y-axis: {ylabel}' if ylabel else ''] if x))
        for p in plots:
            if 'formula' in p:
                ranges = [f', {v} from {d.split(":")[0].strip()} to {d.split(":")[1].strip()}'
                          for v, d in (('x', p['domain']), ('y', p['ydomain'] if p['three'] else '')) if ':' in d]
                lines.append((f"{p['name']}: " if p['name'] else '') + ('z' if p['three'] else 'y')
                             + f" = {p['formula']}" + ''.join(ranges))
        series = [p for p in plots if p.get('points')]
        xs = [x for x, _ in series[0]['points']] if series else []
        if series and all([x for x, _ in p['points']] == xs for p in series) and len(xs) <= DATA_ROWS_MAX:
            lines += ['', '| ' + ' | '.join([xlabel or 'x'] + [p['name'] or ylabel or 'y' for p in series]) + ' |',
                      '|' + '---|' * (len(series) + 1)]
            lines += ['| ' + ' | '.join([x] + [p['points'][r][1] for p in series]) + ' |' for r, x in enumerate(xs)]
        else:
            for p in series:
                pts = p['points']
                if len(pts) <= DATA_ROWS_MAX:
                    lines += ['', f"{p['name']}:", ''] if p['name'] else ['']
                    lines += [f"| {xlabel or 'x'} | {ylabel or 'y'} |", '|---|---|']
                    lines += [f'| {x} | {y} |' for x, y in pts]
                else:
                    nx = [v for v in (_number(x) for x, _ in pts) if v is not None]
                    ny = [v for v in (_number(y) for _, y in pts) if v is not None]
                    lines += ['', f"{p['name'] + ': ' if p['name'] else ''}{len(pts)} points" + (f', x from {min(nx):g} to {max(nx):g}' if nx else '')
                                 + (f', y from {min(ny):g} to {max(ny):g}' if ny else '')]
    return [l for l in lines if l is not None]


def _crop_drawn_figures(tex, source_dir, pdf):
    """Figures drawn in the source (see _DRAWN) -> \\includegraphics of the figure cut from the paper's
    PDF; pdf() gives the PDF's path (downloaded on first use) or None. A figure that can't be found
    in the PDF is left as it is (xfig figures are then typeset by _render_pstex_figures)."""
    tex = re.sub(r'^[ \t]*%.*\n', '', tex, flags=re.MULTILINE)          # as _number_figures counts
    tex = re.sub(r'\\iffalse\b.*?\\fi\b', '', tex, flags=re.DOTALL)
    blocks, count = [], 0
    for m in re.finditer(r'\\begin\{figure(\*?)\}.*?\\end\{figure\1\}', tex, re.DOTALL):
        caps = _figure_numbers(m.group(0))
        if len(caps) == 1 and not _TEXT_FIGURE.search(m.group(0)) and \
                ('\\includegraphics' not in m.group(0) or _DRAWN.search(m.group(0))):   # a picture inside a drawing
            blocks.append((count + 1, m.span()))
        count += len(caps)
    path = pdf() if blocks and shutil.which('uv') else None
    if not path:
        return tex
    out_dir = tempfile.mkdtemp(dir=source_dir)
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c', _FIGURE_CROP,
                            path, out_dir, json.dumps([n for n, _ in blocks])], capture_output=True, text=True, timeout=600)
        crops = json.loads(r.stdout or '{}')
    except (subprocess.SubprocessError, ValueError):
        crops = {}
    for n, (a, b) in reversed(blocks):
        crop = crops.get(str(n))
        png = f'drawn-figure-{n}.png'
        if not crop or not _rasterize(crop, 'pdf', os.path.join(source_dir, png)):
            continue
        block = tex[a:b]
        pstex = re.search(r'\\input\{([^}]+\.pstex_t)\}', block)
        source = ''
        if pstex:
            try:
                with open(os.path.join(source_dir, pstex.group(1).strip()), encoding='utf-8', errors='replace') as f:
                    source = f.read()
            except OSError:
                pass
        _FIGURE_LABELS[png] = figure_labels(crop, source or None)
        _FIGURE_DATA[png] = _pgfplots_data(block, source_dir)
        # the figure is now the image with its caption and labels (the drawing code, sub-figures and
        # macros are in the image)
        cap = _figure_numbers(block)[0]
        end = _braced_end(block, cap.end() - 1)
        caption = block[cap.start():end] if end > 0 else ''
        env = re.match(r'\\begin\{(figure\*?)\}(\[[^\]]*\])?', block)
        labels = ''.join(re.findall(r'\\label\{[^}]+\}', block))
        block = (f'{env.group(0)}\n\\centering\n\\includegraphics{{{png}}}\n{caption}{labels}\n'
                 f'\\end{{{env.group(1)}}}')
        tex = tex[:a] + block + tex[b:]
        print(f'Figure {n}: drawn in LaTeX, cut from the PDF', file=sys.stderr)
    shutil.rmtree(out_dir, ignore_errors=True)   # the cut-out PDFs would count as figures of the source
    return tex


def latex_to_markdown(tex_path, tmp_dir, pdf=None):
    """Convert LaTeX to Markdown using pandoc (gfm output, markxiv approach). pdf: a function giving the
    paper's PDF (downloaded on first use), for figures drawn in LaTeX (_crop_drawn_figures)."""
    with open(tex_path, encoding='utf-8', errors='replace') as f:
        raw = f.read()
    # Parse \newtheorem BEFORE preprocessing strips them, to preserve counter-
    # sharing info (e.g. \newtheorem{cor}[thm]{Corollary}).
    source_dir = os.path.dirname(tex_path)
    raw = _inline_inputs(raw, source_dir)
    raw = _split_side_by_side(raw)
    if pdf:
        raw = _crop_drawn_figures(raw, source_dir, pdf)
    raw = _render_pstex_figures(raw, source_dir)
    macros = _source_macros(raw, source_dir)
    nt_data = _parse_newtheorem(raw)
    raw, fig_labels = _number_figures(raw)
    preprocessed = _preprocess_latex(raw)
    # Resolve cross-references: replace \ref{}/\eqref{} with numbers and
    # inject \textbf{N} markers into theorem environments.
    labels = {**_collect_labels(preprocessed, nt_data=nt_data), **fig_labels}
    preprocessed = _resolve_figure_refs(preprocessed, fig_labels)
    preprocessed = _inject_ref_numbers(preprocessed, labels, nt_data=nt_data)
    # Inline .bbl bibliography: try \bibliography{name}.bbl → main.bbl →
    # master.bbl → any .bbl in the source directory.
    def _find_bbl(names):
        for name in names:
            p = os.path.join(source_dir, name + '.bbl')
            if os.path.exists(p):
                return p
        for fname in ('main.bbl', 'master.bbl'):
            p = os.path.join(source_dir, fname)
            if os.path.exists(p):
                return p
        for fname in os.listdir(source_dir):
            if fname.endswith('.bbl'):
                return os.path.join(source_dir, fname)
        return None
    def _sub_bbl(m):
        names = [n.strip() for n in m.group(1).split(',')]
        bbl_path = _find_bbl(names)
        if bbl_path:
            with open(bbl_path, encoding='utf-8', errors='replace') as bf:
                return bf.read()
        return m.group(0)
    preprocessed = re.sub(r'\\bibliography\{([^}]+)\}', _sub_bbl, preprocessed)
    # pandoc takes \newblock for a command with an argument and drops the {\em Journal} after it
    # (in a .bbl and in a thebibliography written in the .tex itself)
    preprocessed = re.sub(r'\\newblock\b\s*', ' ', preprocessed)
    for name in re.findall(r'^[^%\n]*?\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}', preprocessed, re.M):
        name = name.strip()
        path = next((os.path.join(source_dir, name + e) for e in ('', '.eps', '.ps', '.pdf')
                     if os.path.isfile(os.path.join(source_dir, name + e))), None)
        if name not in _FIGURE_LABELS and path:
            _FIGURE_LABELS[name] = figure_labels(path)
    pre_path = os.path.join(tmp_dir, 'preprocessed.tex')
    with open(pre_path, 'w', encoding='utf-8') as f:
        f.write(preprocessed)
    out_path = os.path.join(tmp_dir, 'out.md')
    cwd = os.path.dirname(tex_path)
    # Try standard latex first, fall back to latex-latex_macros (no macro expansion)
    if not _run_pandoc(pre_path, out_path, cwd, 'latex'):
        if os.path.exists(out_path):
            os.remove(out_path)
        if not _run_pandoc(pre_path, out_path, cwd, 'latex-latex_macros'):
            return ''
    with open(out_path, encoding='utf-8', errors='replace') as f:
        md = f.read()
    # Strip YAML frontmatter pandoc may emit
    md = re.sub(r'^---\n.*?\n---\n\n?', '', md, count=1, flags=re.DOTALL)
    md = pandoc_grid_tables(md)
    for key, algo in _ALGORITHMS.items():
        md = re.sub(rf'^[> ]*{key}[ \t]*$', lambda m: algo, md, flags=re.M)
    md = _inline_math_one_line(md)
    # A $$ block is already display math: an equation*/displaymath wrapper inside it is an error to MathJax
    md = re.sub(r'\$\$.*?\$\$', lambda m: re.sub(r'\\(?:begin|end)\{(?:equation|displaymath)\*?\}', '', m.group(0)),
                md, flags=re.S)
    return _strip_ensuremath(_expand_macros(md, macros)).strip()


def _inline_math_one_line(md):
    """$…$ formulas that the source wraps over two lines on one line: Obsidian only renders an inline
    formula whose $ signs are on the same line. $$ blocks and code are left alone."""
    parts = re.split(r'(^```.*?^```[ \t]*$|\$\$.*?\$\$)', md, flags=re.S | re.M)
    for i in range(0, len(parts), 2):
        # an opening $ is followed by a non-space and a closing $ preceded by one, so the end of one
        # formula and the start of the next never pass for a formula
        parts[i] = re.sub(r'(?<![\\$])\$(?![$\s])([^$\n]+(?:\n[^$\n]+)+?)(?<!\s)\$(?!\$)',
                          lambda m: '$' + re.sub(r'\s*\n\s*', ' ', m.group(1)) + '$'
                          if '\n\n' not in m.group(1) else m.group(0), parts[i])
    return ''.join(parts)


def pandoc_grid_tables(md):
    """pandoc's grid tables (written when a cell spans rows) as markdown tables Obsidian shows. A grid
    table with cells merged across columns stays as it is. The ': caption' under a table is numbered
    with all the others later (fix_paper_markdown)."""
    def table(m):
        pipe = grid_table(m.group(1).rstrip('\n').split('\n'), wrapped=True)
        return m.group(0) if pipe is None else pipe + '\n'
    return re.sub(r'^((?:[+|].*[+|][ \t]*\n?)+)', table, md, flags=re.M)

def openalex_free(doi):
    """Free copies of a paper according to OpenAlex: (direct PDF links, page with the free
    version or None). The page is for publishers that block scripts but show the PDF in a browser."""
    data = _get_json(f'https://api.openalex.org/works/doi:{quote(doi)}?select=open_access,best_oa_location,locations')
    if not data or not (data.get('open_access') or {}).get('is_oa'):
        return [], None
    locs = [data.get('best_oa_location') or {}] + [l for l in data.get('locations') or [] if l.get('is_oa')]
    pdfs = list(dict.fromkeys(l['pdf_url'] for l in locs if l.get('pdf_url')))
    page = next((l.get('landing_page_url') or l.get('pdf_url') for l in locs if l.get('landing_page_url') or l.get('pdf_url')), None)
    return pdfs, page

PDF_ORIGINAL_NAME = ''   # file name of the PDF as it was found (server, Downloads, local file): 'filename' field

def _set_pdf_name(name):
    global PDF_ORIGINAL_NAME
    PDF_ORIGINAL_NAME = os.path.basename(name or '').strip()

def _download_pdf(url, tmp_dir, name='free.pdf'):
    """Download a PDF link; the path if it really is a PDF, else None."""
    path = os.path.join(tmp_dir, name)
    _, server_name = fetch_pdf(url, path, 60)
    try:
        with open(path, 'rb') as f:
            ok = f.read(5) == b'%PDF-' and os.path.getsize(path) > 1000
    except OSError:
        ok = False
    if ok:
        _set_pdf_name(server_name)
    return path if ok else None

def fetch_doi_pdf(doi, tmp_dir):
    """Try to download PDF by following a DOI redirect."""
    pdf_path = os.path.join(tmp_dir, 'paper.pdf')
    ctype, server_name = fetch_pdf(f'https://doi.org/{doi}', pdf_path, 20)
    if 'pdf' in ctype.lower() and \
            os.path.exists(pdf_path) and os.path.getsize(pdf_path) > 1000:
        _set_pdf_name(server_name)
        return pdf_path
    return None

def downloads_dir():
    """The folder the browser saves to: DOWNLOADS_DIR, else the system default."""
    if DOWNLOADS_DIR:
        return os.path.expanduser(DOWNLOADS_DIR)
    if sys.platform == 'win32':
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r'Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders') as key:
                return winreg.QueryValueEx(key, '{374DE290-123F-4565-9164-39C4925E467B}')[0]
        except OSError:
            pass
    elif sys.platform.startswith('linux'):
        try:
            # Prints $HOME when no download dir is configured
            path = subprocess.run(['xdg-user-dir', 'DOWNLOAD'], capture_output=True,
                                  text=True, timeout=5).stdout.strip()
            if path and os.path.normpath(path) != os.path.expanduser('~'):
                return path
        except (OSError, subprocess.SubprocessError):
            pass
    return os.path.join(os.path.expanduser('~'), 'Downloads')

_PDF_TEXT = """
import sys, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
doc = pymupdf.open(sys.argv[1])
print(''.join(doc[i].get_text() for i in range(min(2, len(doc)))))
"""

def _pdf_first_pages_text(path):
    """Text of the first two pages: pdftotext, else PyMuPDF via uv, else a raw byte scan."""
    cmds = []
    if shutil.which('pdftotext'):
        cmds.append(['pdftotext', '-l', '2', '-q', path, '-'])
    if shutil.which('uv'):
        cmds.append(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c', _PDF_TEXT, path])
    for cmd in cmds:
        try:
            text = subprocess.run(cmd, capture_output=True, text=True, timeout=60).stdout
            if text.strip():
                return text
        except (OSError, subprocess.SubprocessError):
            pass
    with open(path, 'rb') as f:
        raw = f.read(65536)
    return b' '.join(re.findall(rb'[\x20-\x7e]{4,}', raw)).decode('ascii', errors='ignore')

# IEEE's legacy symbol codes in Crossref metadata (/spl phi/ = φ, /spl times/ = ×); Greek letters
# are looked up by their Unicode name, other codes here
_IEEE_SYMBOLS = {'times': '×', 'infin': '∞', 'le': '≤', 'les': '≤', 'ge': '≥', 'ges': '≥', 'ne': '≠',
                 'plusmn': '±', 'deg': '°', 'sim': '~', 'ap': '≈', 'approx': '≈', 'equiv': '≡', 'cong': '≅',
                 'rarr': '→', 'larr': '←', 'harr': '↔', 'sqrt': '√', 'sum': '∑', 'prod': '∏', 'int': '∫',
                 'partial': '∂', 'nabla': '∇', 'isin': '∈', 'cup': '∪', 'cap': '∩', 'forall': '∀',
                 'exist': '∃', 'micro': 'µ', 'middot': '·', 'prop': '∝', 'ell': 'ℓ', 'dagger': '†',
                 'ndash': '–', 'mdash': '—', 'varphi': 'ϕ', 'vartheta': 'ϑ', 'epsiv': 'ε'}


def ieee_symbols(text):
    """Text with IEEE's /spl name/ codes as the characters they stand for (unknown codes dropped)."""
    def symbol(m):
        name = m.group(1)
        try:
            return unicodedata.lookup(f'GREEK {"CAPITAL" if name[0].isupper() else "SMALL"} LETTER {name.upper()}')
        except KeyError:
            return _IEEE_SYMBOLS.get(name.lower(), '')
    if '/spl' not in text:
        return text
    return re.sub(r'\s{2,}', ' ', re.sub(r'/spl\s+(\w+)/', symbol, text)).strip()


def _title_words_in(title, text, gap=2):
    """True when the title's words (letters and digits) appear in order in text, with at most gap
    other words between two of them: a symbol written differently (φ, ϕ, /spl phi/) doesn't block it."""
    words = [w for w in re.findall(r'[a-z0-9]+', _slug(title)) if len(w) > 1]
    page = re.findall(r'[a-z0-9]+', _slug(text))
    if len(words) < 4:
        return False
    for start in (i for i, w in enumerate(page) if w == words[0]):
        pos = start
        for w in words[1:]:
            nxt = next((j for j in range(pos + 1, min(pos + 2 + gap, len(page))) if page[j] == w), None)
            if nxt is None:
                break
            pos = nxt
        else:
            return True
    return False


def _ocr_fold(text):
    """Text for comparing IDs read by OCR: lower case, no white space, and the letters OCR mixes up
    with digits (O/0, l/I/1) made the same on both sides (SO965-9978(96)… = S0965-9978(96)…)."""
    return re.sub(r'\s+', '', text.lower()).translate(str.maketrans('oli', '011'))


def _pdf_matches(text, doi, title):
    """True when the text of a PDF's first pages carries this DOI (also as OCR misreads it, or only its
    long part after the prefix, like an Elsevier PII), or else this title (also when the page cuts it off
    after most of its words)."""
    text = text.lower()
    if _ocr_fold(doi) in _ocr_fold(text):
        return True
    # Older papers print only the part after the publisher's prefix: Elsevier's PII (S0965-9978(96)00051-8)
    suffix = doi.split('/', 1)[-1]
    if len(re.sub(r'\W', '', suffix)) >= 12 and re.search(r'\d{4}', suffix) and _ocr_fold(suffix) in _ocr_fold(text):
        return True
    # Letters and digits only: survives line breaks and hyphenation in the title
    title = ieee_symbols(title or '')
    key = re.sub(r'[^a-z0-9]', '', _slug(title))
    if (len(key) >= 15 and key in re.sub(r'[^a-z0-9]', '', _slug(text))) or _title_words_in(title, text):
        return True
    words = [w for w in re.findall(r'[a-z0-9]+', _slug(title)) if len(w) > 1]
    least = max(6, -(-len(words) * 3 // 5))   # a cut-off title: its first 60% of words, at least 6
    return any(_title_words_in(' '.join(words[:k]), text) for k in range(len(words) - 1, least - 1, -1))

_SHADOW_SITE = re.compile(r'sci-?hub|libgen|library\.lol|annas-archive|z-lib|zlibrary|booksc|1lib|singlelogin|libstc|nexus', re.I)


def _known_site(url):
    """' (site)' for a page's site in progress messages: arxiv.org, rfc-editor.org, a publisher; '' for a
    shadow (SHADOW_BASE_URL's site, or one of the known ones), which the messages leave out."""
    host = urlparse(url or '').netloc.lower().removeprefix('www.')
    shadow = urlparse(SHADOW_BASE_URL or '').netloc.lower().removeprefix('www.')
    if not host or (shadow and (host == shadow or host.endswith('.' + shadow))) or _SHADOW_SITE.search(host):
        return ''
    return f' ({host})'


def _strip_download_attrs(path):
    """Remove what the browser attached to a download: macOS extended attributes (where from,
    quarantine, download date), Linux user.* attributes, Windows' Zone.Identifier stream."""
    try:
        if sys.platform == 'darwin':
            subprocess.run(['xattr', '-c', path], capture_output=True, timeout=10)
        elif sys.platform == 'win32':
            os.remove(path + ':Zone.Identifier')
        elif hasattr(os, 'listxattr'):
            for attr in os.listxattr(path):
                if attr.startswith('user.'):
                    os.removexattr(path, attr)
    except (OSError, subprocess.SubprocessError):
        pass


def _claim_download(path, doi, label):
    """The PDF found in Downloads for this DOI, first thing: renamed to the DOI
    (10.1080_14697688.2014.917806.pdf; -2, -3… when taken) and download attributes stripped.
    Prints its path ('PDF for DOI … ready: <path>'), so the agent can read it before the note is
    done; afterwards the note and its PDF copy in the vault replace it. The 'filename' field keeps
    the name only for the free version (the publisher's own name); a shadow's name isn't the
    original. Returns the new path (the old one when renaming fails)."""
    _set_pdf_name('' if label == 'shadow' else os.path.basename(path))
    folder, stem = os.path.dirname(path), re.sub(r'[^\w.-]', '_', doi, flags=re.ASCII)
    for n in range(1, 100):
        new = os.path.join(folder, f'{stem}{f"-{n}" if n > 1 else ""}.pdf')
        if os.path.normcase(new) == os.path.normcase(path):
            break
        if os.path.exists(new):
            continue
        try:
            os.rename(path, new)
            path = new
        except OSError:
            pass
        break
    _strip_download_attrs(path)
    print(f'PDF for DOI {doi} ready: {path}', file=sys.stderr, flush=True)
    return path


def wait_for_shadow_pdf(doi, title='', url=None, label='shadow'):
    """Open the shadow page (or another page: url, label) in the browser and wait for the user to save the PDF.

    Shadows sit behind JavaScript browser checks (e.g. DDoS-Guard) that curl
    can't pass, so the download happens in the user's browser. Returns the path of the
    new PDF in the downloads folder whose first pages show this DOI (or title), or None
    after SHADOW_WAIT (0: no limit). PDFs of other papers are skipped, so several runs can wait at
    once; in a batch, PDFs saved since the batch started count too, and one that is already there
    is used without opening the browser.
    Partial downloads (.crdownload, .part, .download) are ignored. The PDF found stays in the
    downloads folder, stripped of its download attributes and renamed to its DOI (_claim_download).
    """
    import webbrowser
    _release_slot()   # no converting while waiting for the user; build_paper takes a slot again
    url    = url or f'{SHADOW_BASE_URL.rstrip("/")}/{doi}'
    folder = downloads_dir()
    if not os.path.isdir(folder):
        print(f'Downloads folder not found: {folder} (set DOWNLOADS_DIR).', file=sys.stderr)
        print(f'Download the PDF for DOI {doi} manually and pass the local file to defuddle.', file=sys.stderr)
        return None
    start  = time.time()
    since  = min(start, float(os.environ.get('DEFUDDLE_BATCH_START') or start))
    before = set(os.listdir(folder))
    # Saved already (in a batch, while other links ran): use it without opening the browser
    for name in sorted(before):
        path = os.path.join(folder, name)
        try:
            if not name.lower().endswith('.pdf') or os.path.getmtime(path) < since or os.path.getsize(path) <= 1000 \
                    or any(n in before for n in (name + '.part', name + '.crdownload', name + '.download')):
                continue
            with open(path, 'rb') as f:
                if f.read(5) != b'%PDF-':
                    continue
        except OSError:
            continue
        if _pdf_matches(_pdf_first_pages_text(path), doi, title):
            print(f'Found {name} in {folder} (saved earlier)', file=sys.stderr)
            return _claim_download(path, doi, label)
    limit  = f'{SHADOW_WAIT // 60} min' if SHADOW_WAIT >= 120 else f'{SHADOW_WAIT} s'
    # The DOI, not the page's address: the address is only for the browser (run_batch sums these lines up)
    home = os.path.expanduser('~')
    shown = '~' + folder[len(home):] if folder.startswith(home + os.sep) else folder
    print(f'Browser opened for DOI {doi} — save the PDF to {shown}; ' + (f'waiting up to {limit}...'
          if SHADOW_WAIT else 'waiting until it appears...'), file=sys.stderr, flush=True)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    sizes, checked = {}, {}
    while not SHADOW_WAIT or time.time() < start + SHADOW_WAIT:
        time.sleep(2)
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for name in names:
            if not name.lower().endswith('.pdf'):
                continue
            path = os.path.join(folder, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            if name in before and st.st_mtime < since:
                continue
            if any(n in names for n in (name + '.part', name + '.crdownload', name + '.download')):
                continue
            # Firefox creates the final name empty while writing .part; wait for a stable size
            if st.st_size > 1000 and sizes.get(name) == st.st_size:
                key = (st.st_size, st.st_mtime)
                if checked.get(name) == key:
                    continue
                checked[name] = key
                with open(path, 'rb') as f:
                    if f.read(5) != b'%PDF-':
                        continue
                text = _pdf_first_pages_text(path)
                if _pdf_matches(text, doi, title):
                    print(f'Found {name}', file=sys.stderr)
                    return _claim_download(path, doi, label)
                other = extract_doi_from_pdf_text(text)
                why   = f'it is a different paper (DOI {other})' if other else f'no DOI {doi} or matching title on its first pages'
                print(f'Skipping {name}: {why}', file=sys.stderr, flush=True)
                print(f'  If it is this paper after all, stop this run and pass it in by hand:\n'
                      f'  defuddle.py {shlex.quote(path)} --doi {doi}' + ('' if SHADOW_WAIT else
                      '  (still waiting for another PDF: no time limit)'), file=sys.stderr, flush=True)
            sizes[name] = st.st_size
    print(f'No PDF for DOI {doi} appeared in {folder} within {limit}.', file=sys.stderr)
    if checked:
        print('If one of the skipped PDFs is this paper, pass its path to defuddle.', file=sys.stderr)
    return None

def pdf_to_markdown(pdf_path):
    """Convert a PDF to markdown + images dict via PDF_PROCESSOR setting.
    A copy fixed by _prepare_pdf() is converted when the PDF needs it; checks use the original.
    With --pages (PAGE_RANGE) only those pages are converted and checked.

    Returns (markdown_str, images_dict, method_name).
    """
    with tempfile.TemporaryDirectory() as tmp:
        prepared = _prepare_pdf(pdf_path, os.path.join(tmp, 'prepared.pdf'), PAGE_RANGE)
        if PAGE_RANGE:
            if prepared == pdf_path:
                print(f'Could not select pages {PAGE_RANGE} (uv missing?) — converting the whole PDF', file=sys.stderr)
            else:
                print(f'Converting pages {PAGE_RANGE} only', file=sys.stderr)
                return _pdf_to_markdown(prepared, prepared)      # checks against those pages, too
        return _pdf_to_markdown(pdf_path, prepared)


def _pdf_to_markdown(pdf_path, convert_path):
    def _try_datalab():
        if not DATALAB_API_KEY:
            return None
        print('Converting PDF via Datalab Marker API...', file=sys.stderr)
        result = curl('https://www.datalab.to/api/v1/marker', '-X', 'POST', '-H', f'X-Api-Key: {DATALAB_API_KEY}', '-F', f'file=@{convert_path}', '-F', 'output_format=markdown', '-F', 'mode=balanced', max_time=55)
        try:
            data = json.loads(result.stdout.decode('utf-8', errors='replace'))
            check_url = data.get('request_check_url')
            if check_url:
                print('Waiting for Datalab conversion...', file=sys.stderr)
                for _ in range(60):
                    time.sleep(5)
                    poll = curl(check_url, '-H', f'X-Api-Key: {DATALAB_API_KEY}', max_time=10)
                    status = json.loads(poll.stdout.decode('utf-8', errors='replace'))
                    if status.get('status') == 'complete':
                        return status.get('markdown', ''), status.get('images', {}), 'datalab'
                    if status.get('status') == 'failed':
                        print(f'Datalab failed: {status.get("error", "")}', file=sys.stderr)
                        return None
                print('Datalab timed out.', file=sys.stderr)
            else:
                print(f'Datalab error: {data.get("error", "no request URL")}', file=sys.stderr)
        except Exception as e:
            print(f'Datalab error: {e}', file=sys.stderr)
        return None

    def _try_local(precise=None):
        if not shutil.which('marker_single'):
            return None
        if precise is None:
            precise = MARKER_PRECISE
            if MARKER_PRECISE == 'auto':
                precise, why = _pdf_needs_precise(convert_path)
                print(f'marker: {"full-page OCR" if precise else "quick mode"} ({why})', file=sys.stderr)
        used['precise'] = precise
        _MARKER_LLM = {   # service, API key flag, model flag
            'gemini': ('marker.services.gemini.GoogleGeminiService', '--gemini_api_key', '--gemini_model_name'),
            'openai': ('marker.services.openai.OpenAIService',       '--openai_api_key', '--openai_model'),
            'claude': ('marker.services.claude.ClaudeService',       '--claude_api_key', '--claude_model_name'),
            'ollama': ('marker.services.ollama.OllamaService',       None,               '--ollama_model'),
        }
        marker_service, key_flag, model_flag = _MARKER_LLM.get(AI_LLM, (None, None, None))
        use_llm = bool(marker_service and (AI_API_KEY or AI_LLM == 'ollama'))
        with tempfile.TemporaryDirectory() as out_dir:
            cmd = _marker_cmd([convert_path, '--output_dir', out_dir, '--output_format', 'markdown'])
            if precise:
                cmd += ['--force_ocr']   # without it inline math can stay broken text (*Xt* instead of $X_t$)
            if use_llm:
                cmd += ['--use_llm', '--llm_service', marker_service]
                if precise:
                    cmd += ['--redo_inline_math']
                if key_flag and AI_API_KEY:
                    cmd += [key_flag, AI_API_KEY]
                # The same models as the summaries and tags: the first one that answers now, since
                # marker takes one model and can't step down to another while converting
                model = available_ai_model()
                cmd += [model_flag, model]
                print(f'Running local marker (with {AI_LLM} LLM, {model})...', file=sys.stderr)
            else:
                print('Running local marker...', file=sys.stderr)
            r = _run_marker(cmd)
            md_files = glob.glob(os.path.join(out_dir, '**', '*.md'), recursive=True)
            if not md_files:
                error = '\n'.join([l for l in r.stderr.splitlines() if l.strip()][-5:])
                if AI_API_KEY:
                    error = error.replace(AI_API_KEY, '<API key>')
                print(f'marker failed (exit {r.returncode}):\n{error}', file=sys.stderr)
                return None
            with open(md_files[0], encoding='utf-8') as f:
                markdown = f.read()
            _IMG_EXT = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
            images_dict = {}
            for img_file in glob.glob(os.path.join(out_dir, '**', '*'), recursive=True):
                if os.path.splitext(img_file)[1].lower() in _IMG_EXT:
                    try:
                        with open(img_file, 'rb') as f:
                            images_dict[os.path.basename(img_file)] = base64.b64encode(f.read()).decode()
                    except Exception:
                        pass
            _fix_mislabelled_figures(images_dict, convert_path)
            return markdown, images_dict, 'marker'

    used = {'precise': False}   # the mode the last local marker run used

    def _convert():
        return _convert_with_processor(_try_local, _try_datalab)

    result = _convert()
    if result is not None:
        expected = _pdf_text_words(pdf_path)
        got = len(result[0].split())
        if expected and expected > 500 and got < expected * INCOMPLETE_RATIO:
            # Try another route instead of the same one again: what trips up one usually converts with
            # another (e.g. full-page OCR losing every page after a merged-in cover page)
            others = []
            if result[2] == 'marker' and used['precise']:
                others.append(('local marker without full-page OCR', lambda: _try_local(precise=False)))
            if result[2] == 'marker' and PDF_PROCESSOR not in ('local', 'local_first'):
                others.append(('Datalab', _try_datalab))
            if result[2] == 'datalab' and PDF_PROCESSOR != 'datalab':
                others.append(('local marker', _try_local))
            for name, attempt in others:
                print(f'Conversion looks incomplete ({got} of about {expected} words) — trying {name}...', file=sys.stderr)
                retry = attempt()
                if retry is not None and len(retry[0].split()) > got:
                    result, got = retry, len(retry[0].split())
                if got >= expected * INCOMPLETE_RATIO:
                    break
            if got < expected * EMPTY_RATIO:
                print(f'PDF conversion failed: only {got} of about {expected} words came through, so nothing '
                      'is saved. Try again later or convert the PDF another way.', file=sys.stderr)
                return '', {}, ''
            if got < expected * INCOMPLETE_RATIO:
                print(f'WARNING: conversion looks incomplete ({got} of about {expected} words in the PDF\'s '
                      'text layer); check the note against the PDF.', file=sys.stderr)

    if result is None:
        if not (PDF_PROCESSOR == 'local_first' and shutil.which('marker_single')):
            print(
                'PDF conversion failed. Install local marker with: pipx install marker-pdf\n'
                'Or set DATALAB_API_KEY (defuddle.py settings or your keys file).',
                file=sys.stderr
            )
        return '', {}, ''

    markdown, images, method = result
    markdown = _clean_pdf_markdown(markdown, images, pdf_path)
    missing = _missing_equations(pdf_path, markdown)
    if missing:
        print(f'WARNING: equation{"s" if len(missing) > 1 else ""} {_number_ranges(missing)} from the PDF '
              'missing in the note (part of the text may be lost there); check it against the PDF.', file=sys.stderr)
    markdown, corrected = correct_code_from_pdf(markdown, pdf_path)
    if corrected:
        print(f'Corrected {corrected} code line{"s" if corrected > 1 else ""} OCR misread (l/1, O/0, quotes), '
              'from the PDF text', file=sys.stderr)
    markdown, repaired = repair_split_code(markdown, pdf_path)
    markdown, restored = restore_listings(markdown, pdf_path)
    if restored:                                  # restored listings can leave a split next to them
        markdown, more = repair_split_code(markdown, pdf_path)
        repaired += more
    if restored:
        print(f'Restored {restored} code listing{"s" if restored > 1 else ""} the conversion lost or broke, from the PDF',
              file=sys.stderr)
    if repaired:
        print(f'Rebuilt {repaired} code listing{"s" if repaired > 1 else ""} split at a docstring, from the PDF', file=sys.stderr)
    offset = int(PAGE_RANGE.split('-')[0]) - 1 if PAGE_RANGE else 0      # pages of the whole PDF
    for first, last in missing_pages(pdf_path, markdown):
        print(f'WARNING: PDF pages {first + offset}–{last + offset} seem to be missing from the note (the '
              f'conversion may have stopped or skipped them); convert just those with --pages '
              f'{first + offset}-{last + offset} and merge them in.', file=sys.stderr)
    missing = _missing_appendices(pdf_path, markdown)
    if missing:
        print(f'WARNING: {", ".join(missing)} from the PDF missing in the note (no heading for '
              f'{"it" if len(missing) == 1 else "them"}); check it against the PDF.', file=sys.stderr)
    return markdown, images, method


# marker asks the LLM for JSON with LaTeX in it, and the model sometimes writes a single backslash:
# '\tag', '\tau', '\text', '\nu', '\frac', '\beta', '\rho' are then valid JSON escapes (tab, newline,
# form feed, backspace, return) and the formula silently loses them; other commands ('\alpha')
# are invalid JSON, and marker retries or drops the block. Repaired before marker parses the reply.
_MARKER_JSON_FIX = r"""
import json, re
_LATEX = set('tag tau text textbf textit textrm textsf texttt textstyle times theta tilde to top tfrac '
             'tanh tan triangle therefore nu neq ne nabla newline not ni nonumber notin nolimits ngeq nleq '
             'frac forall flat beta bar bf big bigg bigl bigr bigm binom bullet backslash bot bmatrix begin '
             'boldsymbol bm boxed rho right rangle rightarrow rm rceil rfloor rbrace Re'.split())
_ESC = re.compile(r'\\(\\|[tnfbr][A-Za-z]*|u[0-9a-fA-F]{4}|["/]|.)', re.S)

def _fix(m):
    t = m.group(1)
    if t == '\\' or t in ('"', '/') or (t[0] == 'u' and len(t) == 5):
        return m.group(0)                      # a real JSON escape
    if t[0] in 'tnfbr' and t not in _LATEX:
        return m.group(0)                      # '\n' before text: a real newline
    return '\\\\' + t                          # a LaTeX command: keep its backslash

class _Json:
    JSONDecodeError = json.JSONDecodeError
    dumps = staticmethod(json.dumps)
    @staticmethod
    def loads(text, *a, **k):
        return json.loads(_ESC.sub(_fix, text), *a, **k)

import marker.services.gemini as _g
_g.json = _Json

# surya sends a whole step (all pages' OCR, layout, tables) to its local model server as one batch
# without a progress bar; show one per batch ('OCR pages: 25%|…| 116/464') for _run_marker to read
try:
    import sys, threading
    from tqdm import tqdm
    import surya.inference.backends.openai_client as _oc
    _STEPS = {'high_accuracy_bbox': 'OCR pages', 'block': 'OCR blocks', 'layout': 'Layout pages',
              'table_rec': 'Tables'}
    _bars, _lock = {}, threading.Lock()
    _one, _batch = _oc._generate_one, _oc.chat_completions_batch

    def _generate_one(item, *a, **k):
        result = _one(item, *a, **k)
        with _lock:
            bar = _bars.pop(id(item), None)   # retries of the same item count once
        if bar:
            bar.update(1)
        return result

    def chat_completions_batch(batch, *a, **k):
        if not batch:
            return _batch(batch, *a, **k)
        step = _STEPS.get(batch[0].prompt_type, str(batch[0].prompt_type))
        bar = tqdm(total=len(batch), desc=step, file=sys.stderr, mininterval=5)
        with _lock:
            _bars.update((id(item), bar) for item in batch)
        try:
            return _batch(batch, *a, **k)
        finally:
            with _lock:
                for item in batch:
                    _bars.pop(id(item), None)
            bar.close()

    _oc._generate_one, _oc.chat_completions_batch = _generate_one, chat_completions_batch
    for _name in ('llamacpp', 'vllm'):
        try:
            _mod = __import__(f'surya.inference.backends.{_name}', fromlist=['x'])
            _mod.chat_completions_batch = chat_completions_batch
        except Exception:
            pass
except Exception:   # another surya version: convert without these bars
    pass
"""

def _marker_cmd(args):
    """marker_single's command with the JSON repair above loaded first: its own Python (from the
    script's first line, without -E, which would also be fine) runs a small bootstrap. Falls back
    to plain marker_single when the script can't be read."""
    exe = shutil.which('marker_single')
    try:
        with open(exe, encoding='utf-8') as f:
            python = f.readline()[2:].split()[0]
        fix_dir = os.path.expanduser('~/.cache/defuddle/marker')
        os.makedirs(fix_dir, exist_ok=True)
        with open(os.path.join(fix_dir, 'defuddle_marker_fix.py'), 'w', encoding='utf-8') as f:
            f.write(_MARKER_JSON_FIX)
    except (OSError, TypeError, IndexError):
        return [exe, *args]
    boot = (f'import sys; sys.path.insert(0, {fix_dir!r}); import defuddle_marker_fix; '
            'from marker.scripts.convert_single import convert_single_cli; '
            'sys.argv[0] = "marker_single"; sys.exit(convert_single_cli())')
    return [python, '-c', boot, *args]


def _run_marker(cmd):
    """Run marker and show that it is working: its progress bars as short lines ('marker:
    Recognizing Text 120/360 (30%)', once per 10% per step) when it draws any, and a line
    every 5 minutes. Returns a CompletedProcess whose stderr holds marker's last lines."""
    # One marker at a time: each loads its own models (several GB) and all share one GPU, so
    # parallel links wait here while their other steps (downloads, metadata, images) go on
    lock = None
    try:
        import fcntl
        lock = open(os.path.join(os.path.expanduser('~/.cache/defuddle'), 'marker.lock'), 'w')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('marker: waiting for another conversion to finish...', file=sys.stderr, flush=True)
            had_slot = bool(_SLOT)
            _release_slot()   # waiting isn't converting: other runs (a web page) can use the slot meanwhile
            fcntl.flock(lock, fcntl.LOCK_EX)
            if had_slot:
                _processing_slot()
    except (ImportError, OSError):   # Windows, or no cache folder: run without waiting
        pass
    _wait_for_memory('marker run')
    env = {**os.environ, **({k: str(MARKER_THREADS) for k in ('OMP_NUM_THREADS', 'MKL_NUM_THREADS')}
                            if MARKER_THREADS else {})}
    nice = (lambda: os.nice(MARKER_NICE)) if MARKER_NICE and hasattr(os, 'nice') else None
    # marker only draws progress bars on a terminal, so give it a pseudo-terminal where possible
    master = None
    if os.name != 'nt':
        import pty
        master, slave = pty.openpty()
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=slave, env=env, preexec_fn=nice)
        os.close(slave)
        read = lambda: os.read(master, 4096)
    else:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
        read = lambda: p.stderr.read1(4096)
    tail, shown, buf, start = [], {}, b'', time.time()
    latest = {}   # the step marker is on and its count: ('OCR pages', '116/464')

    # Progress bars show only every 10%, so also say every 5 minutes that it is still working
    import threading
    done = threading.Event()
    pdf = next((a for a in cmd if a.lower().endswith('.pdf')), None)
    pages = (re.search(r'^Pages:\s+(\d+)', subprocess.run(['pdfinfo', pdf], capture_output=True, text=True).stdout, re.M)
             if pdf and shutil.which('pdfinfo') else None)
    pages = f', {pages.group(1)} pages' if pages else ''

    def heartbeat():
        while not done.wait(300):
            step = f'; {latest["step"]} {latest["count"]}' if latest else ''
            print(f'marker: still converting ({int((time.time() - start) // 60)} min so far{pages}{step})',
                  file=sys.stderr, flush=True)
    threading.Thread(target=heartbeat, daemon=True).start()

    def handle(line):
        line = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', line).strip()   # terminal control codes
        if not line:
            return
        tail.append(line)
        del tail[:-20]
        # without a known terminal width tqdm leaves out the bar: 'OCR pages:  30% 17/56 [00:05<…]'
        m = re.match(r'(.+?):\s+(\d+)%(?:\|.*?\|)?\s*(\d+)/(\d+)', line)
        if m:
            step, pct = m.group(1).strip(), int(m.group(2))
            latest.update(step=step, count=f'{m.group(3)}/{m.group(4)} ({pct}%)')
            if shown.get(step) != pct // 10:
                shown[step] = pct // 10
                print(f'marker: {step} {m.group(3)}/{m.group(4)} ({pct}%)', file=sys.stderr, flush=True)

    while True:
        try:
            chunk = read()
        except OSError:   # the pseudo-terminal closes when marker exits
            break
        if not chunk:
            break
        buf += chunk
        *lines, buf = re.split(rb'[\r\n]', buf)   # tqdm redraws its bar with \r
        for line in lines:
            handle(line.decode('utf-8', 'replace'))
        if MARKER_TIMEOUT and time.time() - start > MARKER_TIMEOUT * 3600:
            p.kill()
            break
    handle(buf.decode('utf-8', 'replace'))
    p.wait()
    done.set()
    if master is not None:
        os.close(master)
    if lock:
        lock.close()   # releases the lock for the next link
    return subprocess.CompletedProcess(cmd, p.returncode, '', '\n'.join(tail))


# A converted PDF normally has 85–125% of the words in the PDF's own text layer; much less
# means part of it was lost (e.g. a conversion that stopped partway through)
PAGE_RANGE = None   # --pages, e.g. '305-393': convert only these pages of a PDF
AS_TYPE = None      # --as doc/paper/book: the type a PDF is saved as, instead of detecting it
PDF_SOURCE = None   # --source: the link a local PDF was saved from

INCOMPLETE_RATIO = 0.7
EMPTY_RATIO      = 0.05   # less than this is a failed conversion: no note is saved

def _missing_equations(path, md):
    """Equation numbers printed in the PDF (a '(12)' on its own line of the text layer) that no
    display equation in the markdown carries. Catches parts lost in the middle of a document."""
    if not shutil.which('pdftotext'):
        return []
    try:
        text = subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True,
                              errors='replace', timeout=300).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    in_pdf = {int(n) for n in re.findall(r'^\s*\((\d{1,3})\)\s*$', text, re.M)}
    if len(in_pdf) < 3:
        return []
    eqs = ' '.join(_display_equations(md))
    in_md = {int(a or b) for a, b in re.findall(r'\((\d{1,3})\)|\\tag\{(\d{1,3})\}', eqs)}
    return sorted(in_pdf - in_md)

def _missing_appendices(path, md):
    """Appendix titles in the PDF ('Appendix A. ...' starting a line of the text layer) that no
    heading in the markdown names, e.g. ['Appendix A']. Catches short appendices that the word
    count and equation checks don't notice."""
    if not shutil.which('pdftotext'):
        return []
    try:
        text = subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True,
                              errors='replace', timeout=300).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    in_pdf = dict.fromkeys(re.findall(r'^\s*Appendix ([A-Z]|\d{1,2})[.:]\s+[A-Z]', text, re.M))
    in_md = set(re.findall(r'^#{1,6}\s+[*_]*Appendix ([A-Z]|\d{1,2})\b', md, re.M))
    return [f'Appendix {a}' for a in in_pdf if a not in in_md]

def _number_ranges(nums):
    """[3, 4, 5, 9] -> '(3)–(5), (9)'."""
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(f'({nums[i]})' if i == j else f'({nums[i]})–({nums[j]})')
        i = j + 1
    return ', '.join(out)

# Fonts that set formulas (TeX's CMMI/CMSY/MSBM…, Latin Modern Math, Word's Cambria Math, publishers'
# AdvMT/MTMI/TeX-…MI sets, Symbol), OCR text layers, and font names that say nothing (AdvP4C4E46, F1, T3)
_MATH_FONT = re.compile(r'CM(?:MI|SY|EX|BSY|MIB)\d|MSBM|MSAM|EU[FSRX]M|RSFS|Math|_(?:MI|SY|EX)$|TeX-\w*(?:MI|SY|EX)\b'
                        r'|AdvMT|AdvPi|MT(?:MI|SY|EX)|Euclid|STIX|XITS|Asana|Symbol', re.I)
_OCR_FONT = re.compile(r'OCR|GlyphLess|Tesseract', re.I)
_OPAQUE_FONT = re.compile(r'AdvP[0-9A-F]{4,}|[A-Z]{1,2}\d+(?:_\d+)?$|Type3', re.I)
_MATH_CHARS = re.compile('[\u0391-\u03a9\u03b1-\u03c9\u2200-\u22ff\u221a\u221e]')


def _pdf_scanned_share(path):
    """Share of the pages whose images together cover most of the page (a scan, perhaps cut into
    strips, perhaps with an invisible text layer on top as on JSTOR), from pdfimages' sizes and
    resolutions."""
    try:
        info = subprocess.run(['pdfinfo', path], capture_output=True, text=True, timeout=60).stdout
        w, h = map(float, re.search(r'^Page size:\s+([\d.]+) x ([\d.]+)', info, re.M).groups())
        pages = int(re.search(r'^Pages:\s+(\d+)', info, re.M).group(1))
        rows = subprocess.run(['pdfimages', '-list', path], capture_output=True, text=True, timeout=120).stdout.splitlines()[2:]
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return 0.0
    covered = {}   # page -> area its images cover, in points²
    for r in rows:
        c = r.split()
        try:
            page, iw, ih, xppi, yppi = int(c[0]), int(c[3]), int(c[4]), float(c[12]), float(c[13])
        except (IndexError, ValueError):
            continue
        if xppi and yppi:
            covered[page] = covered.get(page, 0) + (iw / xppi * 72) * (ih / yppi * 72)
    return sum(a >= 0.6 * w * h for a in covered.values()) / pages if pages else 0.0


def _jpeg_components(data):
    """The number of colour components in a JPEG's frame header (SOF), or None."""
    i = 2
    while i + 9 < len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            return data[i + 9]
        i += 2 + int.from_bytes(data[i + 2:i + 4], 'big')
    return None


def _mislabelled_jpegs(path):
    """{page: [JPEG bytes]} for photos whose PDF colour space has a different number of components
    than the JPEG itself (an RGB JPEG labelled as CMYK): every renderer trusts the label and draws
    black or a striped picture repeated side by side, while the JPEG on its own is fine."""
    try:
        rows = subprocess.run(['pdfimages', '-list', path], capture_output=True, text=True, timeout=120).stdout.splitlines()[2:]
    except (OSError, subprocess.SubprocessError):
        return {}
    suspects = {}   # page -> [(num, comp)]
    for r in rows:
        c = r.split()
        if len(c) > 8 and c[2] == 'image' and c[8] == 'jpeg' and c[6].isdigit():
            suspects.setdefault(int(c[0]), []).append((int(c[1]), int(c[6])))
    found = {}
    with tempfile.TemporaryDirectory() as tmp:
        for page, images in suspects.items():
            subprocess.run(['pdfimages', '-f', str(page), '-l', str(page), '-j', '-p', path, os.path.join(tmp, 'i')],
                           capture_output=True, timeout=120)
            for num, comp in images:
                p = os.path.join(tmp, f'i-{page:03d}-{num:03d}.jpg')
                if os.path.exists(p):
                    with open(p, 'rb') as f:
                        data = f.read()
                    if _jpeg_components(data) not in (None, comp):
                        found.setdefault(page, []).append(data)
    return found


def _fix_mislabelled_figures(images_dict, path):
    """Marker's figures of the photos _mislabelled_jpegs finds, replaced by the JPEGs themselves (when a
    page has as many marker pictures as such photos, matched in order)."""
    for page, jpegs in _mislabelled_jpegs(path).items():
        names = sorted((n for n in images_dict if re.match(rf'_page_{page - 1}_(?:Picture|Figure)_\d+\.', n)),
                       key=lambda n: int(re.search(r'_(\d+)\.\w+$', n).group(1)))
        if len(names) == len(jpegs):
            for name, data in zip(names, jpegs):
                images_dict[name] = base64.b64encode(data).decode()
                print(f'figure {name}: the PDF mislabels its colours, used the photo itself', file=sys.stderr)


def _pdf_needs_precise(path):
    """Whether marker should read this PDF with full-page OCR (MARKER_PRECISE = 'auto'), and why.
    Full-page OCR is what lets marker find inline math (it re-reads only lines OCR marked as math),
    but it costs time and can garble code. So only a PDF that clearly has no math gets the quick
    mode: a native text layer (not a scan), no formula fonts, no math characters, no fonts that hide
    their names."""
    try:
        fonts = subprocess.run(['pdffonts', path], capture_output=True, text=True, timeout=60).stdout.splitlines()[2:]
        text = subprocess.run(['pdftotext', path, '-'], capture_output=True, text=True, timeout=120).stdout
        pages = int(re.search(r'^Pages:\s+(\d+)', subprocess.run(['pdfinfo', path], capture_output=True, text=True,
                                                                  timeout=60).stdout, re.M).group(1))
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return True, 'PDF could not be checked'
    names = [re.sub(r'^[A-Z]{6}\+', '', f.split()[0]) for f in fonts if f.split()]
    if len(text.split()) < 50 * pages:
        return True, 'little or no text layer'
    if _pdf_scanned_share(path) >= 0.5:
        return True, 'scanned pages (an image per page under the text)'
    if any(_OCR_FONT.search(n) for n in names):
        return True, 'text layer from an earlier OCR'
    if (math := sorted({n for n in names if _MATH_FONT.search(n)})):
        return True, f'formula fonts ({", ".join(math[:3])})'
    if len(_MATH_CHARS.findall(text)) >= 0.5 * pages:
        return True, 'math characters in the text'
    if any(_OPAQUE_FONT.fullmatch(n) or _OPAQUE_FONT.match(n) for n in names):
        return True, 'font names that hide what they are'
    return False, 'no math found, native text layer'


def _pdf_text_words(path):
    """Word count of a PDF's text layer (pdftotext), or None when it has none or pdftotext is missing."""
    if not shutil.which('pdftotext'):
        return None
    try:
        text = subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True,
                              errors='replace', timeout=300).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return len(text.split()) or None


def _convert_with_processor(_try_local, _try_datalab):
    """Run the PDF processors in PDF_PROCESSOR order; the first result, or None."""
    if PDF_PROCESSOR == 'local':
        result = _try_local()
    elif PDF_PROCESSOR == 'datalab':
        result = _try_datalab()
    elif PDF_PROCESSOR == 'local_first':
        if not shutil.which('marker_single'):
            print('Local marker not installed — using Datalab...', file=sys.stderr)
            return _try_datalab()
        result = _try_local()
        if result is None:
            # Datalab costs money: never instead of a marker run that failed, unasked
            print('marker failed; not falling back to Datalab (paid). Run it again, or use Datalab '
                  "for this PDF with PDF_PROCESSOR = 'datalab' in defuddle.py.", file=sys.stderr)
    else:  # datalab_first
        result = _try_datalab()
        if result is None:
            print('Datalab unavailable — falling back to local marker...', file=sys.stderr)
            result = _try_local()
    return result


def _thumbnail_pixels(data):
    """Pixels of an image (bytes) shrunk to 64×64, for comparing; None without sips or ImageMagick."""
    magick = shutil.which('magick') or (shutil.which('convert') if os.name != 'nt' else None)
    with tempfile.TemporaryDirectory() as tmp:
        src, out = os.path.join(tmp, 'image'), os.path.join(tmp, 'thumb.bmp')
        with open(src, 'wb') as f:
            f.write(data)
        if shutil.which('sips'):
            cmd = ['sips', '-z', '64', '64', '-s', 'format', 'bmp', src, '--out', out]
        elif magick:
            cmd = [magick, f'{src}[0]', '-resize', '64x64!', f'BMP3:{out}']
        else:
            return None
        subprocess.run(cmd, capture_output=True)
        if not os.path.exists(out):
            return None
        with open(out, 'rb') as f:
            bmp = f.read()
    return bmp[int.from_bytes(bmp[10:14], 'little'):]


def _is_blank_image(path):
    """True for an image of one flat colour (a blank page a converter saved as a figure)."""
    try:
        with open(path, 'rb') as f:
            pixels = _thumbnail_pixels(f.read())
    except OSError:
        return False
    if not pixels or len(pixels) < 64 * 64 * 3:
        return False
    step = len(pixels) // (64 * 64)              # 3 (BGR) or 4 (BGRA) bytes per pixel
    colour = [v for i in range(0, 64 * 64 * step, step) for v in pixels[i:i + 3]]
    return max(colour) - min(colour) < 8


def _drop_duplicate_images(md, images):
    """Remove an image that directly follows a nearly identical one: PDF converters sometimes detect
    one figure twice, with slightly different crops. A figure repeated later on is left alone."""
    out, pos, prev_end, prev_pixels = [], 0, None, None
    for m in re.finditer(r'!\[[^\]]*\]\(([^)\s]+)\)', md):
        raw = _find_image(images, m.group(1))
        try:
            pixels = _thumbnail_pixels(base64.b64decode(raw.split(',', 1)[1] if ',' in raw else raw)) if raw else None
        except Exception:
            pixels = None
        if (pixels and prev_pixels and len(pixels) == len(prev_pixels) and not md[prev_end:m.start()].strip()
                and sum(abs(a - b) for a, b in zip(pixels, prev_pixels)) / len(pixels) < DUPLICATE_IMAGE_DIFF):
            out.append(md[pos:prev_end])
            pos, prev_end = m.end(), m.end()
            continue
        prev_end, prev_pixels = m.end(), pixels
    return ''.join(out) + md[pos:]


def missing_pages(pdf_path, md, min_run=5):
    """Runs of at least min_run consecutive PDF pages whose text is nowhere in the note (e.g. a conversion
    that stopped partway): a page counts as missing when under 10% of its 4-word runs are in the note.
    Returns [(first, last)] (1-based); pages without a text layer don't count as missing."""
    # Both sides as their words of 4+ letters: formulas and short words differ most between PDF and note
    words_of = lambda t: [w for w in re.sub(r'[^a-z]+', ' ', unicodedata.normalize('NFKD', t).lower()).split()
                          if len(w) > 3]
    note = ' ' + ' '.join(words_of(md)) + ' '
    pages = subprocess.run(['pdftotext', pdf_path, '-'], capture_output=True, text=True, timeout=300).stdout.split('\f')
    runs, start = [], None
    for i, text in enumerate(pages, 1):
        words = words_of(text)
        if len(words) < 40:                     # blank, scanned, formula or nearly empty page: no evidence
            missing = start is not None
        else:                                   # a page that made it in has many of its 4-word runs in the
            chunks = [' '.join(words[j:j + 4]) for j in range(0, len(words) - 4, 4)]   # note, a lost one ~none
            missing = sum(f' {c} ' in note for c in chunks) < 0.1 * len(chunks)
        if missing and start is None:
            start = i
        elif not missing and start is not None:
            if i - start >= min_run:
                runs.append((start, i - 1))
            start = None
    if start is not None and len(pages) - start + 1 >= min_run:
        runs.append((start, len(pages)))
    return runs


_QUOTE_DEBRIS = re.compile(r"^\s*['’‘\"]{1,3}(?:\s+['’‘\"]{1,3})?\s*,?\s*$")


_CONFUSABLE = str.maketrans({'l': '1', 'I': '1', '|': '1', 'O': '0', 'o': '0', '’': "'", '‘': "'", '“': '"', '”': '"'})
_STRAIGHT_QUOTES = str.maketrans({'’': "'", '‘': "'", '“': '"', '”': '"'})   # code never has typeset quotes


def correct_code_from_pdf(md, pdf_path):
    """Code lines that OCR misread (applyPtS1OnT1 for applyPtSlOnT1: l/1/I, O/0, curly quotes) replaced by
    the PDF text layer's characters, when the two differ only in such look-alike characters; other code
    is left alone. Spacing and indentation stay the note's. Returns (md, number of lines corrected)."""
    if '```' not in md:
        return md, 0
    layout = subprocess.run(['pdftotext', '-layout', pdf_path, '-'], capture_output=True, text=True,
                            timeout=300).stdout
    squash = lambda l: re.sub(r'\s+', '', l)
    exact = {squash(l) for l in layout.split('\n')}
    lookalike = {}
    for l in layout.split('\n'):
        if len(l.strip()) >= 8:
            lookalike.setdefault(squash(l).translate(_CONFUSABLE), l.strip())
    out, fence, fixed = [], False, 0
    for line in md.split('\n'):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        elif fence and len(line.strip()) >= 8 and squash(line) not in exact:
            pdf_line = lookalike.get(squash(line).translate(_CONFUSABLE))
            good = squash(pdf_line or '').translate(_STRAIGHT_QUOTES)
            if pdf_line and good != squash(line):
                # Swap only the look-alike characters; the note's spacing stays (the PDF's can be off)
                chars, good = list(line), iter(good)
                for n, ch in enumerate(chars):
                    if not ch.isspace():
                        chars[n] = next(good)
                line = ''.join(chars)
                fixed += 1
        out.append(line)
    return '\n'.join(out), fixed


def _rebuild_listing(lines, page_of, i, j):
    """Lines i..j of the PDF's layout text as one code listing (see repair_split_code), or None when a
    section heading or prose (outside docstrings) lies in between."""
    in_doc = False
    for k in range(i, j + 1):
        if re.match(r'^\s*\d+(?:\.\d+)+\.?\s+[A-Z]', lines[k]):
            return None
        if not in_doc and len(lines[k].split()) >= 9 and not re.search(r'[=()\[\]#:\'"]', lines[k]):
            return None
        in_doc ^= len(re.findall(r"\'\'\'|’’’|\"\"\"", lines[k])) % 2 == 1
    # Each page of the listing keeps its own relative indentation; a continuation page starts at the
    # indentation the code had before the break: one deeper after ':', one shallower after return,
    # level with its if/try for else/elif/except/finally, at 0 for def/class/a #--- separator
    # Not code: page headers ('306   MULTIPROCESSING AND VECTORIZATION') and figure/table captions on a
    # page the listing runs across
    junk = lambda l: re.match(r'^\s*(\d+\s{3,}[A-Z][A-Z ,:&-]+|[A-Z][A-Z ,:&-]+\s{3,}\d+)\s*$', l) or \
        re.match(r'^\s*(?:FIGURE|TABLE|EXHIBIT|CHART)\s+[\dA-Z]+(?:\.\d+)*\s{2,}\S', l)
    code, page, offset = [], None, 0
    for k in range(i, j + 1):
        l = lines[k].replace('’', "'").replace('‘', "'").replace('–', '-').replace('−', '-').rstrip()  # typographic minus
        if junk(l):
            continue
        if page_of[k] != page:
            page = page_of[k]
            seg = [lines[n] for n in range(k, j + 1) if page_of[n] == page and lines[n].strip() and not junk(lines[n])]
            head = seg[0].strip() if seg else ''
            filled = [c for c in code if c.strip()]
            # the statement the code before the break belongs to: back past continuation lines (after a
            # trailing backslash or an unclosed bracket)
            n = len(filled) - 1
            while n > 0 and (filled[n - 1].rstrip().endswith('\\') or
                             sum(filled[n - 1].count(o) - filled[n - 1].count(c) for o, c in ('()', '[]', '{}')) > 0):
                n -= 1
            last = filled[n] if filled else None
            ind = lambda c: len(c) - len(c.lstrip())
            if last is None or re.match(r'(def|class)\b|#\s*[-—–]{3,}', head):
                target = 0
            elif re.match(r'(else|elif|except|finally)\b', head):
                opener = next((c for c in reversed(code) if c.strip() and ind(c) < ind(last)
                               and re.match(r'(if|elif|try|for|while|with)\b', c.strip())), None)
                target = ind(opener) if opener else max(ind(last) - 4, 0)
            else:
                target = ind(last) + (4 if last.rstrip().endswith(':') else 0)
                if re.match(r'(return|raise|break|continue|pass)\b', last.strip()):
                    target = max(target - 4, 0)
            offset = target - (len(seg[0]) - len(seg[0].lstrip()) if seg else 0)   # its first line continues
        code.append(' ' * max(len(l) - len(l.lstrip()) + offset, 0) + l.lstrip() if l.strip() else '')
    # A listing indented in steps other than 4 (the PDF's own spacing): steps of 4
    steps = sorted({len(c) - len(c.lstrip()) for c in code if c.strip()} - {0})
    if steps and steps[0] != 4 and all(x % steps[0] == 0 for x in steps):
        code = [' ' * ((len(c) - len(c.lstrip())) // steps[0] * 4) + c.lstrip() if c.strip() else '' for c in code]
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(code)).strip('\n').split('\n')


_LISTING_CAPTION = re.compile(r'^\s*(?:snippet|listing|code(?: listing)?|program|algorithm)\s+(\d+(?:\.\d+)*)\b', re.I)


def _valid_python(code):
    """True when code parses as Python 3, or as Python 2 (print statements, xrange; older books use it)."""
    import ast
    py2 = re.sub(r'^(\s*(?:[^#\n]*:\s*)?)print\b\s*(?!\()(.*)$', r'\1print(\2)', code, flags=re.M)
    for src in (code, py2):
        try:
            ast.parse(src.replace('–', '-'))
            return True
        except (SyntaxError, ValueError):
            pass
    return False


def _valid_code(code):
    """Whether a listing is whole code: Python is parsed (Python 2 too), R by R's own parser when R is
    installed; otherwise, and for other languages, brackets and quotes must balance and no line may be
    prose. Catches listings cut off halfway or with text glued on."""
    if re.search(r'^\s*(?:def |class |import |from \S+ import |elif |print\b)|:\s*(?:#.*)?$', code, re.M) and \
            not re.search(r'<-|%>%|\bfunction\s*\(', code):
        return _valid_python(code)
    if re.search(r'<-|%>%|\bfunction\s*\(|\blibrary\(', code) and shutil.which('Rscript'):
        r = subprocess.run(['Rscript', '-e', 'invisible(parse(file("stdin")))'], input=code, capture_output=True,
                           text=True, timeout=60)
        return r.returncode == 0
    text = re.sub(r'#.*|//.*|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', '', code)   # no comments or strings
    if any(text.count(a) != text.count(b) for a, b in ('()', '[]', '{}')) or text.count('"') % 2 or text.count("'") % 2:
        return False
    return not any(len(l.split()) >= 9 and not re.search(r'[=()\[\]{}<>;:#$%&|]', l) for l in code.split('\n'))


def restore_listings(md, pdf_path):
    """Put back numbered code listings ('SNIPPET 16.4', 'Listing 3.1') that the converter lost or broke: the
    listing is read from the PDF's text layer under its caption, up to where the prose resumes, and replaces
    the code under the same caption in the note when that misses half its lines or isn't valid code while
    the PDF's listing is (_valid_code: Python, R, others); fragments of the listing right after it (a
    split-off docstring) go too.
    Returns (md, number restored)."""
    if not re.search(r'(?im)^\W*(?:snippet|listing|code|program|algorithm)\s+\d', md):
        return md, 0
    layout = subprocess.run(['pdftotext', '-layout', pdf_path, '-'], capture_output=True, text=True,
                            timeout=300).stdout
    lines, page_of = [], []
    for n, page in enumerate(layout.split('\f')):
        page_lines = page.split('\n')
        lines += page_lines
        page_of += [n] * len(page_lines)
    key = lambda l: re.sub(r'\s+', '', l.replace('’', "'").replace('‘', "'"))
    header = re.compile(r'^\s*(\d+\s{3,}[A-Z][A-Z ,:&-]+|[A-Z][A-Z ,:&-]+\s{3,}\d+)\s*$')
    keyword = re.compile(r'\s*(?:import|from|def|class|return|yield|for|if|elif|else|while|try|except|finally|with|'
                         r'print|raise|pass|break|continue|global|lambda|#|@)\b')
    prose = lambda l: not keyword.match(l) and (len(l.split()) >= 5 and not re.search(r'[=()\[\]#:\'"{}]', l)) or \
        re.match(r'^\s*\d+(?:\.\d+)+\.?\s+[A-Z]', l) or re.match(r'^\s*(?:FIGURE|TABLE|EXHIBIT)\s+\d', l) or \
        re.fullmatch(r'\s*[A-Z][A-Z ,:&-]{3,}', l) or re.match(r'^\s*\d+\s+https?://', l) or \
        (len(l.split()) >= 8 and l.rstrip().endswith('.') and not re.search(r'[=()\[\]#\'"]', l))
    restored = 0
    for c, cap in enumerate(lines):
        m = _LISTING_CAPTION.match(cap)
        if not m:
            continue
        i = c + 1
        while i < len(lines) and lines[i].strip() and lines[i].strip().isupper() and not re.search(r'[=(]', lines[i]):
            i += 1                                # caption continues in capitals
        j, k, in_doc = None, i, False
        while k < len(lines) and k < i + 400:
            l = lines[k]
            if not in_doc and (_LISTING_CAPTION.match(l) or (l.strip() and prose(l) and not header.match(l))):
                break                             # (a docstring's sentences are part of the listing)
            if l.strip() and not header.match(l):
                j = k
            in_doc ^= len(re.findall(r"'''|’’’|\"\"\"|”””", l)) % 2 == 1
            k += 1
        if j is None:
            continue
        code = _rebuild_listing(lines, page_of, i, j)
        if not code or len([x for x in code if x.strip()]) < 2:
            continue
        # The note's code under the same caption: its code blocks up to the next text
        # (the caption line itself, followed by code, not a sentence mentioning the listing)
        cm = next((x for x in re.finditer(rf'(?im)^\W*(?:snippet|listing|code(?: listing)?|program|algorithm)\s+'
                                          rf'{re.escape(m.group(1))}\b.*$', md)
                   if len(x.group(0).split()) <= 20 and re.match(r'\s*```', md[x.end():])), None)
        if not cm:
            continue
        blocks = re.compile(r'\s*(?:```[^\n]*\n.*?\n```[ \t]*\n?|---\s*\n)*', re.S).match(md, cm.end())
        assert blocks   # (...)* also matches nothing
        span = md[cm.end():blocks.end()]
        have = {key(x) for x in re.findall(r'^.*$', span, re.M)}
        want = [key(x) for x in code if len(x.strip()) > 3]
        note_code = '\n'.join(re.findall(r'```[^\n]*\n(.*?)\n```', span, re.S))
        mostly_there = want and sum(w in have for w in want) >= 0.5 * len(want)
        if not want or (mostly_there and _valid_code(note_code)):
            continue                              # the note's listing is fine
        if not _valid_code('\n'.join(code)):    # only a listing that is whole, valid code replaces the note's
            continue
        # Fragments of the same listing after it (a docstring split off as text or a further code block):
        # paragraphs whose every line is in the PDF's listing
        # (compared on words: the note may write the docstring with LaTeX); figures in between are kept
        words = lambda t: re.findall(r'[a-z0-9]+', re.sub(r'\\[a-zA-Z]+', ' ', t.lower()))
        listing_words = ' ' + ' '.join(words('\n'.join(code))) + ' '
        start = end = blocks.end()
        kept = []
        for para in re.finditer(r'(?s)\n*(.+?)(?:\n\s*\n|\Z)', md[start:]):
            text = para.group(1).strip()
            if re.match(r'!\[|\*\*(?:FIGURE|TABLE|EXHIBIT)\b', text):
                kept.append(text)
            elif text.strip('-` \n'):
                # a fragment's words run on, in order, in the listing (prose sharing its words doesn't)
                w = words(re.sub(r'```[^\n]*', '', text))
                if len(w) < 3 or f' {" ".join(w)} ' not in listing_words:
                    break
            end = start + para.end()                  # (positions count from the listing's end)
        md = (md[:cm.end()] + '\n\n```\n' + '\n'.join(code) + '\n```\n\n' + ''.join(k + '\n\n' for k in kept)
              + md[end:].lstrip('\n'))
        restored += 1
    return md, restored


def repair_split_code(md, pdf_path):
    """Rebuild code listings a converter split apart: at a page break (two code blocks with only blank lines
    or --- between them; the second often unindented), or at a docstring in typographic quotes (’’’):
    code block ending in quote debris, the docstring as paragraphs, then the rest of the code.
    The listing is taken from the PDF's text layer, from its first to its last code line, with its
    indentation; straight quotes, page headers left out. Returns (md, number repaired)."""
    blocks = list(re.finditer(r'^```[^\n]*\n(.*?)\n```[ \t]*$', md, re.S | re.M))
    broken = []
    for x, y in zip(blocks, blocks[1:]):
        a, b, gap = x.group(1).split('\n'), y.group(1).split('\n'), md[x.end():y.start()]
        page_break = all(l.strip() in ('', '---') for l in gap.split('\n'))   # nothing but page-break glue
        if gap.count('\n') <= 30 and not re.search(r'^#{1,6} ', gap, re.M) and (page_break or
                _QUOTE_DEBRIS.match(a[-1]) or any(_QUOTE_DEBRIS.match(l) for l in b[:3])):
            broken.append((x, y))
    if not broken:
        return md, 0
    layout = subprocess.run(['pdftotext', '-layout', pdf_path, '-'], capture_output=True, text=True,
                            timeout=300).stdout
    # pdftotext puts each page's leftmost text at column 0, so a listing's indentation shifts at a page
    # break; the body text's margin on each page is the fixed reference
    lines, page_of, prose = [], [], []
    for n, page in enumerate(layout.split('\f')):
        page_lines = page.split('\n')
        lines += page_lines
        page_of += [n] * len(page_lines)
        indents = [len(l) - len(l.lstrip()) for l in page_lines if len(l.split()) >= 8 and len(l.strip()) > 60]
        prose.append(max(set(indents), key=indents.count) if indents else None)
    key = lambda l: re.sub(r'_{3,}$', '', re.sub(r'\s+', '', l.replace('’', "'").replace('‘', "'")))  # no '_____' junk
    keys = [key(l) for l in lines]

    def where(k):
        """PDF lines matching k: exactly, else nearly (the converter can alter code, e.g. getYX → getXY)."""
        found = [n for n, x in enumerate(keys) if x == k]
        return found or [n for n, x in enumerate(keys) if x and abs(len(x) - len(k)) <= len(k) // 5
                         and difflib.SequenceMatcher(None, x, k).ratio() >= 0.85]
    out, pos, repaired = [], 0, 0
    for x, y in broken:
        if x.start() < pos:                     # part of a listing rebuilt already
            continue
        a, b = x.group(1).split('\n'), y.group(1).split('\n')
        first = next((key(l) for l in a if l.strip() and not _QUOTE_DEBRIS.match(l)), '')
        last = next((key(l) for l in reversed(b) if l.strip() and not _QUOTE_DEBRIS.match(l)), '')
        old = [key(l) for l in a + b if l.strip() and not _QUOTE_DEBRIS.match(l)]
        code = None
        # The same first line can open several listings (a function shown again, extended): use the
        # occurrence whose listing holds everything the two blocks held
        ends = set(where(last))
        for i in where(first):
            j = next((k for k in range(i + 1, min(i + 200, len(keys))) if k in ends), -1)
            if j < 0 or j - i + 1 > 1.5 * (len(a) + len(b) + md[x.end():y.start()].count('\n')) + 10:
                continue
            candidate = _rebuild_listing(lines, page_of, i, j)
            if candidate is None:
                continue
            have = {key(l) for l in candidate}
            if sum(k in have for k in old) >= 0.9 * len(old):
                code = candidate
                break
        if code is None:
            continue
        out += [md[pos:x.start()], '```\n' + '\n'.join(code) + '\n```']
        pos, repaired = y.end(), repaired + 1
    return ''.join(out) + md[pos:], repaired


_CONTINUED = re.compile(r'(?i)^\W*(?:(?:table|exhibit)\s+[\w.]+\W*)?(?:continued|continues|cont(?:\'?d|’d)?\.?)\W*$')


_FOOTNOTE_LINE = re.compile(r'^\s*(?:<sup>\d{1,3}</sup>|\[\^\w+\]:?|\d{1,3}\s)\s*\S')


def merge_split_tables(md):
    """Join a table split over pages: the next table follows with only blank lines, a --- divider and at
    most one '(continued)' line in between, has as many columns, and repeats the header, starts with a
    data row as its 'header' (mostly numbers, or shaped like the rows), or follows a '(continued)' line.
    Repeats for tables split over more than two pages. Returns (md, number merged)."""
    total = 0
    while True:
        md, merged = _merge_split_tables_once(md)
        total += merged
        if not merged:
            return md, total


def _trim_empty_columns(rows):
    """Table rows without the trailing columns that are empty in every row (converters add some)."""
    cells = [[c.strip() for c in r.strip().strip('|').split('|')] for r in rows]
    is_sep = lambda cs: all(re.fullmatch(r':?-+:?', c) for c in cs if c)
    width = max((max((n + 1 for n, c in enumerate(cs) if c), default=0) for cs in cells if not is_sep(cs)), default=0)
    if not width or all(len(cs) <= width for cs in cells):
        return rows
    return ['| ' + ' | '.join((cs + [''] * width)[:width]) + ' |' for cs in cells]


def _merge_split_tables_once(md):
    lines, out, merged, i = md.split('\n'), [], 0, 0
    cells = lambda l: [c.strip() for c in l.strip().strip('|').split('|')]
    is_row = lambda l: l.lstrip().startswith('|') and l.rstrip().endswith('|')
    is_sep = lambda l: is_row(l) and all(re.fullmatch(r':?-+:?', c) for c in cells(l) if c)
    numeric = lambda row: sum(bool(re.fullmatch(r'[-−+]?[\d.,]+%?|[-−+]?\.\d+', c.replace(' ', ''))) for c in row
                              if c) >= max(1, len([c for c in row if c]) / 2)
    while i < len(lines):
        out.append(lines[i])
        # end of a table: this row, with no row after it
        if is_row(lines[i]) and not (i + 1 < len(lines) and is_row(lines[i + 1])):
            start = len(out) - 1
            while start > 0 and is_row(out[start - 1]):
                start -= 1
            table = out[start:]
            j, glue, continued, footnotes = i + 1, [], False, []
            while j < len(lines) and len(glue) <= 6 and not is_row(lines[j]):
                if lines[j].strip() in ('', '---'):
                    glue.append(lines[j])
                elif _CONTINUED.match(lines[j].strip()) and not continued:
                    continued = True
                    glue.append(lines[j])
                elif _FOOTNOTE_LINE.match(lines[j]) or footnotes and not lines[j].lstrip().startswith('#'):
                    footnotes.append(lines[j])           # the page's footnote (and its next paragraph): a page
                    glue.append(lines[j])                # break; it goes below the joined table
                else:
                    break
                j += 1
            nxt = []
            k = j
            while k < len(lines) and is_row(lines[k]):
                nxt.append(lines[k])
                k += 1
            # (compared without trailing columns that are empty throughout: converters add some)
            if len(table) >= 3 and len(nxt) >= 2:
                table, nxt = _trim_empty_columns(table), _trim_empty_columns(nxt)
                out[start:] = table
                lines[j:k] = nxt
            # After '(continued)' with the same header (its filled cells), a part of another width is padded
            if (continued and len(table) >= 3 and len(nxt) >= 2 and is_sep(table[1]) and is_sep(nxt[1])
                    and [c.lower() for c in cells(nxt[0]) if c] == [c.lower() for c in cells(table[0]) if c]
                    and len(cells(nxt[0])) != len(cells(table[0]))):
                width = max(len(cells(table[0])), len(cells(nxt[0])))
                pad = lambda r: '| ' + ' | '.join((cells(r) + [''] * width)[:width]) + ' |'
                table = [pad(r) if not is_sep(r) else '|' + '|'.join(['---'] * width) + '|' for r in table]
                nxt = [pad(r) if not is_sep(r) else '|' + '|'.join(['---'] * width) + '|' for r in nxt]
                out[start:] = table
                lines[j:k] = nxt
            if (len(table) >= 3 and is_sep(table[1]) and j + 1 < len(lines) and is_row(lines[j]) and is_sep(lines[j + 1])
                    and len(cells(lines[j])) == len(cells(table[0])) and len(glue) <= 6):
                head2, head1 = cells(lines[j]), cells(table[0])
                same = [c.lower() for c in head2] == [c.lower() for c in head1]
                # Its 'header' is shaped like the first table's rows (e.g. a name, then numbers), not its header
                shape = lambda row: ['' if not c else 'n' if numeric([c]) else 't' for c in row]
                like_rows = shape(head2) == shape(cells(table[-1])) != shape(head1)
                if same or like_rows or numeric(head2) and not numeric(head1) or continued or footnotes:
                    rows = [] if same else [lines[j]]            # its 'header' is a data row
                    k = j + 2
                    while k < len(lines) and is_row(lines[k]):
                        rows.append(lines[k])
                        k += 1
                    out += rows
                    out[start:] = [r for n, r in enumerate(out[start:]) if not (n and is_sep(r) and is_sep(out[start + n - 1]))]
                    if footnotes:
                        lines[k:k] = [''] + footnotes
                    merged += 1
                    i = k
                    continue
        i += 1
    return '\n'.join(out), merged


def fix_list_markers(md):
    """List items that repeat the document's own marker (converters add a Markdown marker in front):
    '1. **4. Re-allocation:**' → '4. **Re-allocation:**' (the document's number; a list may start at any
    number, so 1, 2, 3 / 4, 5 split by a page break stays 4, 5), '- • Problem' → '- Problem', and items
    numbered '1.1' or '(a)', which Markdown can't number, as bullets that keep their label.
    Items labelled '(1)', '**(2)**' (also after a Markdown marker: '1. (1) …') become '1.', '2.' when they
    continue a sequence. Code blocks are left alone."""
    out, fence, last = [], False, 0
    for line in md.split('\n'):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        m = None if fence else re.match(r'^(\s*)(?:\d{1,3}[.)]\s+)?(?:\*\*\((\d{1,3})\)\*\*|__\((\d{1,3})\)__|\((\d{1,3})\))\s+(?=\S)', line)
        num = int(next(g for g in m.groups()[1:] if g)) if m else 0
        if m and num in (1, last + 1):
            last = num
            line = f'{m.group(1)}{last}. ' + line[m.end():]
        if not fence:
            line = re.sub(r'^(\s*)[-*+]\s+[•◦▪‣·●○■□]\s*', r'\1- ', line)
            line = re.sub(r'^(\s*)\d{1,3}[.)]\s+([*_]{0,2})(\d{1,3})[.)]\s+', r'\1\3. \2', line)
            line = re.sub(r'^(\s*)\d{1,3}[.)]\s+([*_]{0,2})(\d{1,3}(?:\.\d{1,3})+)\.?([*_]{0,2})\s+',
                          lambda m: f'{m.group(1)}- **{m.group(3)}** ' if not m.group(2) else
                          f'{m.group(1)}- {m.group(2)}{m.group(3)}{m.group(4)} ', line)
            line = re.sub(r'^(\s*)\d{1,3}[.)]\s+(?=\(?(?:[a-z]|[ivx]{1,4})\)\s)', r'\1- ', line)
        out.append(line)
    return '\n'.join(out)


_ROMAN = {'i': 1, 'v': 5, 'x': 10, 'l': 50}


def _roman(s):
    """The value of a lower-case Roman numeral up to l (50), or 0 when it isn't one."""
    if not re.fullmatch(r'l?x{0,3}(?:ix|iv|v?i{0,3})', s or '') or not s:
        return 0
    vals = [_ROMAN[c] for c in s]
    return sum(-v if i + 1 < len(vals) and v < vals[i + 1] else v for i, v in enumerate(vals))


def label_lists(md):
    """Paragraphs labelled (i), (ii), (iii)… or (a), (b), (c)… or i., ii., iii.… (pandoc writes LaTeX's
    enumerate[(i)] like that; Obsidian doesn't see a list in it) as list items that keep their label:
    '- (i) …'. Only a run of at least two labels in sequence that starts at (i) or (a), with no heading
    in between, counts; (i) is a Roman one or the letter after (h) depending on its neighbours. Code
    blocks are left alone."""
    lines = md.split('\n')
    marker = re.compile(r'^(\(([a-z]|[ivxl]{1,6})\)|([ivxl]{1,6})\.)(?:[ \t]+(?=\S)|[ \t]*$)')   # text may follow on the next line
    cands, fence = [], False                     # (line index, label, style)
    for i, line in enumerate(lines):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        elif fence:
            continue
        elif line.startswith('#'):
            cands.append((i, None, None))        # a heading ends a run
        elif (m := marker.match(line)) and (i == 0 or not lines[i - 1].strip()):
            cands.append((i, m.group(2) or m.group(3), 'paren' if m.group(2) else 'dot'))
    def follows(a, b, roman):
        if roman:
            return _roman(b) == _roman(a) + 1 > 1
        return len(a) == len(b) == 1 and ord(b) == ord(a) + 1
    k = 0
    while k < len(cands):
        i, label, style = cands[k]
        if label in ('i', 'a'):
            for roman in ((True, False) if label == 'i' else (False,)):
                run = [cands[k]]
                for nxt in cands[k + 1:]:
                    if nxt[1] is None or nxt[2] != style or not follows(run[-1][1], nxt[1], roman):
                        break
                    run.append(nxt)
                if len(run) >= 2:
                    for j, _, _ in run:
                        lines[j] = '- ' + lines[j]
                    k += len(run) - 1
                    break
        k += 1
    return '\n'.join(lines)


def drop_empty_quotes(md):
    """Remove blocks with nothing in them but line breaks: quotes of '> \\' or '>' lines and paragraphs
    of bare '\\' lines, which pandoc makes of LaTeX's \\\\ (in an empty quote or centre block, or left
    behind when a keywords line is taken out). Code blocks and $$ formula blocks are left alone."""
    parts = re.split(r'(^```.*?^```[ \t]*$|^\$\$.*?^\$\$[ \t]*$)', md, flags=re.S | re.M)
    for i in range(0, len(parts), 2):
        paras = re.split(r'(\n[ \t]*\n)', parts[i])
        for j in range(0, len(paras), 2):
            lines = paras[j].strip('\n').split('\n')
            if paras[j].strip() and all(re.fullmatch(r'[ \t]*(?:>[ \t]*)?\\?[ \t]*', l) for l in lines):
                paras[j] = ''
        parts[i] = re.sub(r'\n{3,}', '\n\n', ''.join(paras))
    return ''.join(parts)


def fix_reference_list(md):
    """Numbered references as one list: '- [1] …' → '- \\[1\\] …' (Obsidian renders '- [1] ', any single
    character in brackets, as a checkbox), and '[1] …' paragraphs in a run of two or more references, or
    next to such a list item, become list items too, without blank lines between them. Code blocks are
    left alone; '[1](…)' links and '[1]: …' definitions don't match."""
    lines, fence, refs = md.split('\n'), False, {}
    for i, line in enumerate(lines):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        m = None if fence else re.match(r'^(\s*)([-*+]\s+)?\\?\[(\d{1,4})\\?\]\s+(?=\S)', line)
        if m:
            refs[i] = m
    nonblank = lambda i, step: next((j for j in range(i + step, len(lines) if step > 0 else -1, step)
                                     if lines[j].strip()), None)
    keep = {i for i, m in refs.items() if m.group(2) or nonblank(i, -1) in refs or nonblank(i, 1) in refs}
    out, in_refs = [], False
    for i, line in enumerate(lines):
        if i in keep:
            m = refs[i]
            line, in_refs = f'{m.group(1)}- \\[{m.group(3)}\\] ' + line[m.end():], True
        elif not line.strip():
            if in_refs and nonblank(i, 1) in keep:
                continue
            in_refs = False
        out.append(line)
    return '\n'.join(out)


def join_page_breaks(md):
    """Paragraphs or list items cut in two by a page break, joined again: a text block that doesn't end
    like a sentence, followed by one that starts with a lowercase letter."""
    blocks = re.split(r'\n{2,}', md)
    plain = lambda b: bool(b) and not re.match(r'\s*(?:#|!\[|\||\$\$|>|```|~~~|<|\[\^)', b)
    out = []
    for b in blocks:
        if out and plain(out[-1]) and plain(b) and re.match(r'[a-z]', b) and not re.match(r'[a-z]\s+[A-Z]', b) \
                and not re.search(r'[.:;!?)\]"”*_`$]\s*$', out[-1]) and out[-1].count('```') % 2 == 0:
            # 'b Econometric Institute' (an affiliation's footnote letter) is not a continued sentence
            if re.search(r'[a-z]-\s*$', out[-1]):    # a word hyphenated across the break: presenta- / tion
                out[-1] = re.sub(r'-\s*$', '', out[-1]) + b.lstrip()
            else:
                out[-1] = out[-1].rstrip() + ' ' + b.lstrip()
        else:
            out.append(b)
    return '\n\n'.join(out)


def restore_tex_escapes(md):
    """LaTeX commands read as escapes somewhere upstream (JSON from an LLM step): \\frac as form feed + 'rac',
    \\beta as backspace + 'eta', \\rho as carriage return + 'ho', \\theta as tab + 'heta' inside a formula."""
    md = md.replace('\x0c', '\\f').replace('\x08', '\\b')
    md = re.sub(r'\r(?=[a-z])', r'\\r', md)          # not a Windows line ending
    return re.sub(r'\$[^$\n]*\$', lambda m: m.group(0).replace('\t', '\\t'), md)


def _clean_pdf_markdown(md, images, pdf_path=None):
    """Tidy marker/Datalab output for Obsidian: remove page anchors and links, descriptions without
    an image, and figures detected twice; split image descriptions that wrap other images; warn
    about display equations that won't render."""
    md = unescape_in_html(sup_symbols(md))
    md = restore_tex_escapes(md)
    md = join_page_breaks(fix_list_markers(md))
    md, _ = merge_split_tables(md)
    # The AI step sometimes wraps one panel's image inside another's description:
    # ![Description 1: ![](a.jpeg) | Description 2: caption](b.jpeg) -> both images
    md = re.sub(r'!\[Description \d+: (!\[[^\]]*\]\([^)\s]+\)).*?\]\(([^)\s]+\.(?:jpe?g|png|gif|webp))\)',
                r'\1\n\n![](\2)', md, flags=re.S)
    md = _separate_inline_math(md)
    md = _tags_out_of_environments(_attach_equation_numbers(md))
    md = _bold_titles_to_headings(md)
    md = _normalize_heading_levels(md)
    md = repair_equations(md, pdf_path)
    md = re.sub(r'!\[[^\]]*\]\(\s*\)[ \t]*\n*', '', md)
    md = re.sub(r'<span id="[^"]*">\s*</span>', '', md)
    md = re.sub(r'\[((?:\\.|[^\]\\])*)\]\(#page-[\d-]+\)',
                lambda m: re.sub(r'\\([\[\]])', r'\1', m.group(1)), md)
    return _drop_duplicate_images(md, images)

# Numbered headings: (kind, pattern). A marker's punctuation ('.', ')', ':', a dash or none) is part of its
# style, so '1.' sections and '1)' items can be different levels. First match wins.
_P = r'(?:[.):]|\s*[-–—])'   # punctuation after a marker
_HEADING_STYLES = [
    ('upper3',  re.compile(r'^(?:Appendix\s+)?[A-Z]\.\d{1,2}\.\d{1,2}[.):]?\s')),   # appendix sections: A.1.1
    ('upper2',  re.compile(r'^(?:Appendix\s+)?[A-Z]\.\d{1,2}[.):]?\s')),              # A.1, Appendix B.1.
    ('appendix', re.compile(r'^(?:[A-Z][.):]?\s+)?Appendix\b()')),        # "Appendix B", "A Appendix: Details"
    ('arabic3', re.compile(r'^\d{1,2}\.\d{1,2}\.\d{1,2}[.):]?\s')),
    ('arabic2', re.compile(r'^\d{1,2}\.\d{1,2}[.):]?\s')),
    ('arabic',  re.compile(rf'^\d{{1,2}}({_P}?)\s+\S')),
    ('roman',   re.compile(rf'^[IVX]{{1,5}}({_P})\s')),
    ('upper',   re.compile(rf'^[A-Z]({_P})\s')),
    ('lroman',  re.compile(rf'^[ivx]{{1,5}}({_P})\s')),
    ('lower',   re.compile(rf'^[a-z]({_P})\s')),
    ('pnum',    re.compile(r'^\(\d{1,2}\)()\s')),
    ('proman',  re.compile(r'^\([ivx]{1,4}\)()\s')),
    ('plower',  re.compile(r'^\([a-z]\)()\s')),
]
# A one-letter roman numeral right after the previous letter is that letter: "I." after "H.", "(i)" after "(h)"
_LETTER_OF = {'roman': 'upper', 'lroman': 'lower', 'proman': 'plower'}

# Letters and roman numerals without punctuation ("A Introduction", "IV Results"): only numbering when
# the document has two of them in sequence, since "A Model of Trading" also starts with a letter
_BARE_STYLES = [('roman',  re.compile(r'^([IVX]{1,5})\s+[A-Z]')),
                ('upper',  re.compile(r'^([A-Z])\s+[A-Z]')),
                ('lroman', re.compile(r'^([ivx]{1,4})\s+[A-Za-z]')),
                ('lower',  re.compile(r'^([a-z])\s+[A-Za-z]'))]

def _marker_value(kind, marker):
    if kind in ('roman', 'lroman'):
        vals = {'i': 1, 'v': 5, 'x': 10}
        n = [vals[c] for c in marker.lower()]
        return sum(-v if i + 1 < len(n) and v < n[i + 1] else v for i, v in enumerate(n))
    return ord(marker.lower()) - ord('a') + 1

def _heading_style(title):
    """(kind, style) of a numbered heading, e.g. ('upper', 'upper:') for 'A: Data'; None if not numbered."""
    for kind, rx in _HEADING_STYLES:
        m = rx.match(title)
        if m:
            punct = (m.group(1) or '').strip() if m.groups() else ''
            return kind, kind + ('-' if punct in ('-', '–', '—') else punct)
    return None

def _bare_numbering(titles):
    """{index: kind} for headings numbered without punctuation, where that kind has two markers in sequence."""
    seen = {}
    for i, t in enumerate(titles):
        if _heading_style(t):
            continue
        for kind, rx in _BARE_STYLES:
            m = rx.match(t)
            if m:
                seen.setdefault(kind, []).append((i, _marker_value(kind, m.group(1))))
                break
    out = {}
    for kind, hits in seen.items():
        vals = {v for _, v in hits}
        if any(v + 1 in vals for v in vals):
            out.update({i: kind for i, _ in hits})
    return out

def _normalize_heading_levels(md):
    """Give numbered section headings consistent levels (marker guesses levels from font size).
    Numbering can be 1 / I / i / A / a followed by '.', ')', ':', a dash or nothing, or (1) / (i) / (a).
    The style that comes first is the main level and each style that appears later one level deeper;
    '2.1' always sits right below '2.' and '2.1.1' below that. Main sections become ##, right below
    the note's title. Appendices ('Appendix B', 'A Appendix: ...') are main sections and A.1 / A.1.1 sit
    like 2.1 / 2.1.1. Only for documents with at least two headings in the main style."""
    matches = list(re.finditer(r'^(#{1,6}) +(.+)$', md, re.M))
    titles = [re.sub(r'[*_]', '', m.group(2)).strip() for m in matches]
    bare = _bare_numbering(titles)
    found, prev_letter = [], {}
    for i, (m, t) in enumerate(zip(matches, titles)):
        ks = _heading_style(t) or ((bare[i], bare[i]) if i in bare else None)
        if not ks:
            continue
        kind, style = ks
        letter = re.match(r'^\(?([A-Za-z])(?:[.):]|\s)', t)
        if kind in _LETTER_OF and letter:
            punct = style[len(kind):]
            prev = prev_letter.get(_LETTER_OF[kind] + punct)
            if prev and ord(letter.group(1)) == ord(prev) + 1:
                kind, style = _LETTER_OF[kind], _LETTER_OF[kind] + punct
        if kind in _LETTER_OF.values() and letter:
            prev_letter[style] = letter.group(1)
        found.append((m.start(1), m.end(1), kind, style))
    if not found:
        return md
    order = []
    for *_, kind, style in found:
        if kind not in ('arabic2', 'arabic3', 'upper2', 'upper3', 'appendix') and style not in order:
            order.append(style)
    deeper = [s for s in ('arabic2', 'arabic3') if any(f[3] == s for f in found)]
    first_arabic = next((i for i, s in enumerate(order) if s.startswith('arabic')), None)
    if first_arabic is not None:        # 2.1 and 2.1.1 sit directly below 2.
        order[first_arabic + 1:first_arabic + 1] = deeper
    else:
        order += deeper
    if not order or sum(1 for f in found if f[3] == order[0]) < 2:
        return md
    # Appendix numbering follows the main numbering: Appendix = main level, A.1 = 2.1, A.1.1 = 2.1.1
    level = {'appendix': 0, 'upper2': 1, 'upper3': 2}
    for a, b, kind, style in reversed(found):
        depth = level[kind] if kind in level else order.index(style)
        md = md[:a] + '#' * min(2 + depth, 6) + md[b:]
    return md

def _bold_titles_to_headings(md):
    """A bold line on its own that is a section title ('**Appendix C. Relaxing ...**', '**3. Results**',
    '**2.1 Data**') becomes a heading; marker sometimes outputs titles as bold text. Its level is
    set by _normalize_heading_levels (appendices: ##)."""
    title = (r'(?:Appendix\s+(?:[A-Z]|\d{1,2})\b|\d{1,2}\.\d{1,2}\.?\s|(?:\d{1,2}|[IVX]{1,5}|[A-Z])[.):]\s)'
             r'[^*\n]{2,120}?')
    return re.sub(rf'(?:^|(?<=\n\n))\*\*({title})\*\*[ \t]*(?=\n\n|\n?$)',
                  lambda m: '## ' + m.group(1).strip(), md)

def _attach_equation_numbers(md):
    """Equation numbers the converter left outside their formula, put back as \\tag{N}: a '(17)' or
    '\\quad (18)' line right after a $$ block, a '\\quad (19)' at the end of the formula itself, and a
    table whose rows are only '| $formula$ | (4) |' (the number in its own cell; the norm bars
    '\\|' that the table cells swallowed, left as '\\ ', are restored)."""
    num = r'\((\d{1,3}[a-z]?)\)'
    tagged = lambda body, n: body if '\\tag' in body else body.rstrip() + f' \\tag{{{n}}}'
    lines, out, i = md.split('\n'), [], 0
    while i < len(lines):
        line = lines[i]
        if line.strip() == '$$':                             # a display block
            j = next((k for k in range(i + 1, len(lines)) if lines[k].strip() == '$$'), None)
            if j is None:
                out.append(line); i += 1; continue
            body = '\n'.join(lines[i + 1:j])
            m = re.search(rf'(?:\\q?quad\s*|,\s*)+{num}\s*[.,]?\s*$', body)
            if m and '\\tag' not in body:
                body = tagged(body[:m.start()], m.group(1))
            k = j + 1
            if k < len(lines) and not lines[k].strip():
                k += 1
            after = re.fullmatch(rf'\s*(?:\\q?quad\s*)*{num}\s*', lines[k]) if k < len(lines) else None
            if after and '\\tag' not in body:
                body, j = tagged(body, after.group(1)), k
            out += ['$$', body, '$$']
            i = j + 1
            continue
        if line.startswith('|'):                             # a table of numbered formulas only
            j = i
            while j < len(lines) and lines[j].startswith('|'):
                j += 1
            rows = [l for l in lines[i:j] if not re.fullmatch(r'[|\s:-]+', l)]
            eqs = [re.fullmatch(rf'\|(?:\s*\|)*\s*\$([^$]+)\$\s*\|\s*{num}\s*\|', r) for r in rows]
            if rows and all(eqs):
                for m in eqs:
                    body = m.group(1).strip()
                    if body.count('\\ ') % 2 == 0:
                        body = body.replace('\\ ', '\\|')
                    out += ['$$', f'{body} \\tag{{{m.group(2)}}}', '$$', '']
                i = j
                continue
            out += lines[i:j]
            i = j
            continue
        out.append(line)
        i += 1
    return '\n'.join(out)


def _tags_out_of_environments(md):
    """Obsidian's math renderer rejects \\tag inside aligned/split/gathered/...: move a single tag
    after \\end{...}; with several tags, write the numbers as text, e.g. '\\qquad (5.11)'."""
    env = r'(aligned|align\*?|gathered|split|array|cases|[pbv]?matrix)'

    def fix(m):
        inner = m.group(2)
        tags = re.findall(r'\\tag\*?\{([^}]*)\}', inner)
        if not tags:
            return m.group(0)
        if len(tags) == 1:
            inner = re.sub(r'\s*\\tag\*?\{[^}]*\}', '', inner)
            return f'\\begin{{{m.group(1)}}}{inner}\\end{{{m.group(1)}}} \\tag{{{tags[0]}}}'
        inner = re.sub(r'\\tag\*?\{([^}]*)\}', r'\\qquad (\1)', inner)
        return f'\\begin{{{m.group(1)}}}{inner}\\end{{{m.group(1)}}}'
    return re.sub(rf'\\begin\{{{env}\}}(.*?)\\end\{{\1\}}', fix, md, flags=re.S)

def _separate_inline_math(md):
    """'$s^1$$d$' (two inline formulas side by side) reads as a display-equation marker in
    Obsidian; put a space between them. Lines that are display equations are left alone."""
    return '\n'.join(l if l.lstrip().startswith('$$') else re.sub(r'(\$[^$\n]+?)\$\$(?=[^$\s][^$\n]*\$)', r'\1$ $', l)
                     for l in md.split('\n'))

def _display_equations(md):
    """Contents of display equations: $$ on its own lines around them, or around a whole line."""
    return (re.findall(r'^[ \t]*\$\$[ \t]*\n(.*?)\n[ \t]*\$\$[ \t]*$', md, re.S | re.M) +
            re.findall(r'^[ \t]*\$\$(?!\s*$)(.+?)\$\$[ \t]*$', md, re.M))

_EQ_LEFT, _EQ_RIGHT = re.compile(r'\\left(?![a-zA-Z])'), re.compile(r'\\right(?![a-zA-Z])')
# Formula tokens: environments, row breaks, \left/\right with their delimiter, escaped braces, commands, text
_EQ_TOKEN = re.compile(r'\\begin\{[^{}]*\}|\\end\{[^{}]*\}|\\\\(?:\[[^\]]*\])?'
                       r'|\\(?:left|right)\s*(?:\\[{}|]|\\[a-zA-Z]+|[^a-zA-Z\s\\])'
                       r'|\\[{}]|\\[a-zA-Z]+|\\.|[{}&]|[^\\{}&]+', re.S)


def _eq_unbalanced(eq):
    """True when a formula's braces or \\left/\\right don't pair up (Obsidian can't render it)."""
    return (len(re.findall(r'(?<!\\)\{', eq)) != len(re.findall(r'(?<!\\)\}', eq)) or
            len(_EQ_LEFT.findall(eq)) != len(_EQ_RIGHT.findall(eq)))


def balance_equation(eq):
    """A formula with its braces and \\left/\\right paired, so it renders: a missing } or \\right.
    goes where its group ends (end of the formula before closing punctuation, a row break or &, or an
    environment's end), a stray } is dropped, and a \\right without \\left gets \\left. at the start
    of its group. The brackets may not land exactly where the author had them, but it renders."""
    cut = len(eq.rstrip(' \t\n.,;'))           # closing punctuation stays last
    body, tail = eq[:cut], eq[cut:]
    out, stack = [], []                       # stack: [kind, position in out], kind '{', 'left' or 'env'
    def close_lefts():                        # \left…\right can't cross a row, a column or an environment
        while stack and stack[-1][0] == 'left':
            stack.pop()
            out.append(r'\right.')
    for tok in _EQ_TOKEN.findall(body):
        if tok.startswith('\\begin{'):
            stack.append(['env', len(out)])
        elif tok.startswith('\\end{'):
            while stack and stack[-1][0] != 'env':
                out.append(r'\right.' if stack.pop()[0] == 'left' else '}')
            if stack:
                stack.pop()
        elif tok.startswith('\\\\') or tok == '&':
            close_lefts()
        elif tok == '{':
            stack.append(['{', len(out)])
        elif tok == '}':
            close_lefts()
            if not (stack and stack[-1][0] == '{'):
                continue                      # a } without its {
            stack.pop()
        elif _EQ_LEFT.match(tok):
            stack.append(['left', len(out)])
        elif _EQ_RIGHT.match(tok):
            if stack and stack[-1][0] == 'left':
                stack.pop()
            else:                             # no \left in this group: open one at its start
                out.insert(stack[-1][1] + 1 if stack else 0, r'\left.')
        out.append(tok)
    while stack:
        kind = stack.pop()[0]
        out.append({'left': r'\right.', '{': '}', 'env': ''}[kind])
    return ''.join(out) + tail


# Formula check with MathJax, the engine Obsidian renders math with: installed once with npm into this
# folder (no global install); without Node the check falls back to pairing brackets
MATHJAX_DIR = '~/.cache/defuddle/mathjax'
_MATHJAX_VERSION = '3.2.2'
_MATHJAX_CHECK = r"""// JSON list of TeX formulas on stdin -> JSON list: null when it renders, else MathJax's error message
const {mathjax} = require('mathjax-full/js/mathjax.js');
const {TeX} = require('mathjax-full/js/input/tex.js');
const {SVG} = require('mathjax-full/js/output/svg.js');
const {liteAdaptor} = require('mathjax-full/js/adaptors/liteAdaptor.js');
const {RegisterHTMLHandler} = require('mathjax-full/js/handlers/html.js');
const {AllPackages} = require('mathjax-full/js/input/tex/AllPackages.js');
RegisterHTMLHandler(liteAdaptor());
// noundefined/noerrors would draw an unknown command or an error in red instead of reporting it
const packages = AllPackages.filter(p => !['noundefined', 'noerrors'].includes(p));
const doc = mathjax.document('', {InputJax: new TeX({packages, formatError: (jax, err) => { throw err; }}),
                                  OutputJax: new SVG({fontCache: 'none'})});
let input = '';
process.stdin.on('data', d => input += d).on('end', () => {
  process.stdout.write(JSON.stringify(JSON.parse(input).map(tex => {
    try { doc.convert(tex, {display: true}); return null; } catch (e) { return String(e.message || e); }
  })));
});
"""


def mathjax_errors(formulas):
    """MathJax's error message for each formula (None where it renders), or None when MathJax can't
    run (no Node). MathJax is installed with npm into MATHJAX_DIR the first time it is needed."""
    if not formulas:
        return []
    if not shutil.which('node'):
        return None
    folder = os.path.expanduser(MATHJAX_DIR)
    try:
        if not os.path.isdir(os.path.join(folder, 'node_modules', 'mathjax-full')):
            if not shutil.which('npm'):
                return None
            print('Installing MathJax for the formula check (once)...', file=sys.stderr)
            os.makedirs(folder, exist_ok=True)
            subprocess.run(['npm', 'install', '--silent', '--no-audit', '--no-fund', '--prefix', folder,
                            f'mathjax-full@{_MATHJAX_VERSION}'], capture_output=True, timeout=600)
            if not os.path.isdir(os.path.join(folder, 'node_modules', 'mathjax-full')):
                return None
        script = os.path.join(folder, 'check.js')
        if not os.path.exists(script) or open(script, encoding='utf-8').read() != _MATHJAX_CHECK:
            with open(script, 'w', encoding='utf-8') as f:
                f.write(_MATHJAX_CHECK)
        r = subprocess.run(['node', script], input=json.dumps(formulas), capture_output=True, text=True, timeout=300)
        errors = json.loads(r.stdout)
        return errors if len(errors) == len(formulas) else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _pdf_pages_text(path):
    """Text of each page of a PDF (pdftotext; pages split at form feeds), or []."""
    if not shutil.which('pdftotext'):
        return []
    try:
        return subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True, timeout=120).stdout.split('\f')
    except (OSError, subprocess.SubprocessError):
        return []


def _pdf_page_image(path, page):
    """One page of a PDF (1-based) as a 150 dpi JPEG, or None."""
    if not shutil.which('pdftoppm'):
        return None
    with tempfile.TemporaryDirectory() as tmp:
        try:
            subprocess.run(['pdftoppm', '-f', str(page), '-l', str(page), '-r', '150', '-jpeg', '-singlefile',
                            path, os.path.join(tmp, 'page')], capture_output=True, timeout=60)
            with open(os.path.join(tmp, 'page.jpg'), 'rb') as f:
                return f.read()
        except (OSError, subprocess.SubprocessError):
            return None


def _prose(text):
    """Text without math, for finding it in a PDF's text layer (formulas come out jumbled there)."""
    return re.sub(r'\$\$.*?\$\$|\$[^$\n]*\$|\\[a-zA-Z]+|[*_#>|]', ' ', text, flags=re.S)


def _eq_problem(eq):
    """What doesn't pair up in a formula, in words: 'one { more than }, one \\left without \\right'."""
    count = lambda n, a, b: f'{["", "one", "two", "three"][n] if n < 4 else n} {a} more than {b}'
    braces = len(re.findall(r'(?<!\\)\{', eq)) - len(re.findall(r'(?<!\\)\}', eq))
    lr = len(_EQ_LEFT.findall(eq)) - len(_EQ_RIGHT.findall(eq))
    parts = ([count(abs(braces), '{' if braces > 0 else '}', '}' if braces > 0 else '{')] if braces else []) + \
            ([count(abs(lr), '\\left' if lr > 0 else '\\right', '\\right' if lr > 0 else '\\left')] if lr else [])
    return ', '.join(parts)


def _equation_page(pages, before, after):
    """The PDF page (1-based) holding the prose around an equation: the page with the most of its
    distinctive words (4+ letters, the 40 before and after it), or None when no page clearly has them."""
    words = lambda t: re.findall(r'[a-z]{4,}', t.lower())
    key = set(words(_prose(before))[-40:] + words(_prose(after))[:40])
    if len(key) < 5:
        return None
    scores = [len(key & set(words(text))) for text in pages]
    best = max(range(len(scores)), key=scores.__getitem__, default=None)
    return best + 1 if best is not None and scores[best] >= max(5, 0.4 * len(key)) else None


def reread_equation(eq, before, after, pdf_path, pages, problem, error_of):
    """A display equation read again from its PDF page by the AI model (the page as an image), when
    the converted version doesn't render (problem: why, e.g. MathJax's error). The page is found by the
    prose around the equation. If the answer still has an error (error_of: MathJax's message or None),
    the model gets it back, up to 3 rounds. None unless the result renders and is clearly the same equation."""
    page = _equation_page(pages, before, after)
    image = _pdf_page_image(pdf_path, page) if page else None
    if not image:
        return None
    words = lambda t: [w for w in re.findall(r'[a-z0-9]+', t.lower()) if len(w) > 2]
    before_w, after_w = words(_prose(before))[-8:], words(_prose(after))[:8]
    compact = lambda t: re.sub(r'\s+', '', t)
    current, why = eq, problem
    for _ in range(3):
        prompt = (f'This image is page {page} of a paper. It has a display equation right after the text '
                  f'"…{" ".join(before_w)}" and before "{" ".join(after_w)}…". This is our transcription of it:\n\n{current}\n\n'
                  f'It does not render: {why}. Compare it with the equation in the image and reply with the complete, '
                  'corrected equation in LaTeX that renders without errors in MathJax: every { closed by }, every \\left '
                  'paired with a \\right in the same row, every environment closed, and only standard commands (write '
                  'out any command MathJax does not know, e.g. a macro the paper defined itself). Keep our style and the '
                  'equation number as in our transcription, and restore anything missing (exponents, primes, brackets). '
                  'Reply with only the LaTeX, without $$, \\[ \\] or code fences.')
        try:
            reply = ai_request(prompt, timeout=120, image=('image/jpeg', image))
        except Exception:
            return None
        new = re.sub(r'^\s*(?:```\w*|\$\$|\\\[)\s*|\s*(?:```|\$\$|\\\])\s*$', '', reply or '').strip()
        if not new or difflib.SequenceMatcher(None, compact(eq), compact(new)).ratio() < 0.6:
            return None                           # not recognisably the same equation
        why = error_of(new)
        if not why:
            end = re.search(r'[.,;]\s*$', eq)     # the sentence's punctuation after the equation
            return new + end.group(0).strip() if end and not re.search(r'[.,;]\s*$', new) else new
        current = new                             # still an error: show the model its answer and the new error
    return None

def repair_equations(md, pdf_path=None):
    """Display equations that won't render in Obsidian, found with MathJax (mathjax_errors; without it,
    by unpaired braces or \\left/\\right): read again from the PDF page with the problem described
    (reread_equation) when the PDF is at hand, else, for bracket problems, made renderable by
    balance_equation. A WARNING names what was closed or is still broken, to check against the PDF."""
    patterns = ((r'^[ \t]*\$\$[ \t]*\n(.*?)\n[ \t]*\$\$[ \t]*$', re.S | re.M), (r'^[ \t]*\$\$(?!\s*$)(.+?)\$\$[ \t]*$', re.M))
    formulas = [m.group(1) for pattern, flags in patterns for m in re.finditer(pattern, md, flags)]
    errors = mathjax_errors(formulas)
    if errors is None:                        # no MathJax: unpaired brackets are what we can see
        problems = {eq: _eq_problem(eq) for eq in formulas if _eq_unbalanced(eq)}
        error_of = lambda tex: _eq_problem(tex) or None
    else:
        problems = {eq: (f'MathJax says "{err}"' + (f' ({_eq_problem(eq)})' if _eq_unbalanced(eq) else ''))
                    for eq, err in zip(formulas, errors) if err}
        def error_of(tex):
            err = (mathjax_errors([tex]) or [None])[0]
            return (f'MathJax says "{err}"' if err else '') or (_eq_problem(tex) if _eq_unbalanced(tex) else None)
    if not problems:
        return md
    reread, fixed, failed, pages = [], [], [], None
    def label(eq):
        num = re.search(r'(?:\\tag\{|\()(\d+[a-z]?)[)}]\s*$', eq.strip())
        return f'({num.group(1)})' if num else repr(eq.strip()[:40] + '…')
    def fix(eq, before, after):
        nonlocal pages
        if eq not in problems:
            return eq
        if pdf_path:
            pages = _pdf_pages_text(pdf_path) if pages is None else pages
            new = reread_equation(eq, before, after, pdf_path, pages, problems[eq], error_of)
            if new:
                reread.append(label(eq))
                return new
        new = balance_equation(eq) if _eq_unbalanced(eq) else eq
        if new != eq and not error_of(new):
            fixed.append(label(eq))
            return new
        failed.append(f'{label(eq)}: {problems[eq]}')
        return eq
    for pattern, flags in patterns:
        out, pos = [], 0
        for m in re.finditer(pattern, md, flags):
            out += [md[pos:m.start(1)], fix(m.group(1), md[max(0, m.start() - 800):m.start()], md[m.end():m.end() + 800])]
            pos = m.end(1)
        md = ''.join(out) + md[pos:]
    if reread:
        print(f'Read {len(reread)} display equation(s) again from the PDF page, as the converted version '
              f'did not render: {", ".join(reread[:10])}', file=sys.stderr)
    if fixed:
        print(f'WARNING: closed unpaired brackets in {len(fixed)} display equation(s) so they render: '
              f'{", ".join(fixed[:10])}; check them against the PDF.', file=sys.stderr)
    if failed:
        print(f'WARNING: {len(failed)} display equation(s) won\'t render in Obsidian: {"; ".join(failed[:10])}; '
              'check them against the PDF.', file=sys.stderr)
    return md

def unescape_in_html(md):
    """Markdown escapes inside inline HTML (marker writes <sup>\\*</sup>): Obsidian shows the backslash,
    so it is dropped before punctuation (LaTeX commands are left alone)."""
    return re.sub(r'<(sup|sub|span|small|mark|u|ins|del)\b([^>]*)>(.*?)</\1>',
                  lambda m: f'<{m.group(1)}{m.group(2)}>' + re.sub(r'\\([`*_\[\]()#+\-.!|~])', r'\1', m.group(3))
                            + f'</{m.group(1)}>', md, flags=re.S)

def _latex_braced_arg(content, cmd):
    """Extract the content of \\cmd{...} with proper nested-brace handling."""
    m = re.search(r'\\' + re.escape(cmd) + r'\s*\{', content)
    if not m:
        return ''
    start = m.end()
    depth = 1
    i = start
    while i < len(content) and depth:
        if content[i] == '{':
            depth += 1
        elif content[i] == '}':
            depth -= 1
        i += 1
    return content[start:i - 1]

def _latex_strip_markup(s):
    """Remove LaTeX commands/braces, leaving plain text."""
    s = re.sub(r'\$[^$]*\$', '', s)           # strip inline math ($^1$, $^{1,2}$, etc.)
    # Remove \cmd{...} recursively (won't handle deep nesting but good enough)
    for _ in range(5):
        s = re.sub(r'\\[a-zA-Z]+\{([^{}]*)\}', r'\1', s)
    s = re.sub(r'\\[a-zA-Z]+\s*', '', s)
    s = re.sub(r'[{}]', '', s)
    s = re.sub(r'\s+', ' ', s)
    return s.strip()

_LATEX_ACCENTS = {"'": '\u0301', '`': '\u0300', '"': '\u0308', '^': '\u0302', '~': '\u0303', '=': '\u0304',
                  '.': '\u0307', 'u': '\u0306', 'v': '\u030c', 'H': '\u030b', 'c': '\u0327', 'k': '\u0328', 'r': '\u030a'}


def _latex_accents(text):
    """LaTeX accent commands as letters: L\\'opez, L\\'{o}pez, {\\'o} -> López; \\"u -> ü, \\c{c} -> ç, \\v{s} -> š."""
    def accent(m):
        letter = 'i' if m.group(2) in ('\\i', '{\\i}') else m.group(2).strip('{}')
        return unicodedata.normalize('NFC', letter + _LATEX_ACCENTS[m.group(1)])
    text = re.sub(r'\{?\\([\'`"^~=.])\s*(\{?(?:\\i|[A-Za-z])\}?)\}?', accent, text)
    text = re.sub(r'\{?\\([uvHckr])\s*(\{(?:\\i|[A-Za-z])\}|\s[A-Za-z])\}?', lambda m: accent(
        re.match(r'(.)(.*)', m.group(1) + m.group(2).strip())), text)
    return text


def _fuller_names(crossref, latex):
    """True when the LaTeX source names the same people as Crossref (same last names, same order) and
    writes out first names that Crossref only gives as initials ('R. Cont' -> 'Rama Cont')."""
    if not crossref or len(crossref) != len(latex):
        return False
    last = lambda n: _slug(n.split()[-1]) if n.split() else ''
    if [last(a) for a in crossref] != [last(b) for b in latex]:
        return False
    initials = lambda n: bool(re.match(r'^(?:[A-Z]\.\s*-?)+\s', n + ' '))
    return any(initials(a) and not initials(b) for a, b in zip(crossref, latex))


def _metadata_from_latex(tex_path):
    """Extract title and authors from a LaTeX source file."""
    try:
        with open(tex_path, encoding='utf-8', errors='replace') as f:
            content = f.read()

        raw_title = _latex_accents(_latex_braced_arg(content, 'title'))
        # Strip reference/footnote-marker commands entirely (don't preserve their content)
        raw_title = re.sub(r'\\(?:tnoteref|fnref|corref|thanks)\{[^{}]*\}', '', raw_title)
        title = _latex_strip_markup(raw_title)

        # Handle both \author{name\and name} and \author[label]{name} (Elsevier style)
        authors = []
        # Elsevier: multiple \author[...]{Name} lines
        elsevier = re.findall(r'\\author\[[^\]]*\]\{([^}]+)\}', content)
        if elsevier:
            for name in elsevier:
                name = _latex_strip_markup(_latex_accents(name))
                if name:
                    authors.append(name)
        else:
            raw_author = _latex_accents(_latex_braced_arg(content, 'author'))
            raw_author = re.sub(r'\\(?:thanks|tnoteref|fnref|corref)\{[^{}]*\}', '', raw_author)
            raw_author = re.sub(r'(?<!\\)%.*', '', raw_author)                              # comments
            raw_author = re.sub(r'\\(?:[hv]space\*?\{[^{}]*\}|footnotemark(?:\[[^\]]*\])?)', '', raw_author)
            raw_author = re.sub(r'\\(L|l|O|o|ss)(?:\{\}|\b\s*)',                             # \L{}ukasz → Łukasz
                                lambda m: {'L': 'Ł', 'l': 'ł', 'O': 'Ø', 'o': 'ø', 'ss': 'ß'}[m.group(1)], raw_author)
            # \and, \And, \AND separate authors; within one, lines after \\ are affiliations and e-mails
            for name in re.split(r'\\and\b', raw_author, flags=re.I):
                name = _latex_strip_markup(re.split(r'\\\\', name.strip())[0])
                # several people in one part: 'Rama Cont, Arseniy Kukanov and Sasha Stoikov' (each piece
                # a name of two words or more, so 'Smith, John' stays one person)
                people = [p for p in re.split(r'\s*,\s*(?:and\s+)?|\s+and\s+', name) if p]
                if len(people) > 1 and all(2 <= len(p.split()) <= 4 and p[0].isupper() for p in people):
                    authors.extend(people)
                elif name:
                    authors.append(name)

        abstract_m = re.search(r'\\begin\{abstract\}(.*?)\\end\{abstract\}', content, re.DOTALL)
        abstract = abstract_m.group(1).strip() if abstract_m else _latex_braced_arg(content, 'abstract')
        abstract = _latex_strip_markup(abstract)

        return {'title': title, 'authors': authors, 'published': '', 'journal': '',
                'doi': '', 'abstract': abstract}
    except Exception:
        return {}

def _simple_table_cols(s, col_starts):
    """The cells of one simple-table line, cut at the separator line's column starts."""
    cols = []
    for j, start in enumerate(col_starts):
        end = col_starts[j + 1] if j + 1 < len(col_starts) else len(s)
        cols.append(s[start:end].strip() if start < len(s) else '')
    return cols

def _convert_simple_tables(md):
    """Convert pandoc simple tables (space-aligned) to pipe tables for Obsidian."""
    lines = md.split('\n')
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        # Separator line: only dashes and spaces, at least two dash groups
        if re.match(r'^\s*-{2,}(?:\s+-{2,})+\s*$', line) and i > 0:
            col_starts = [m.start() for m in re.finditer(r'-+', line)]
            if len(col_starts) >= 2:
                header_line = out.pop()
                header_cols = _simple_table_cols(header_line, col_starts)
                out.append('| ' + ' | '.join(c or ' ' for c in header_cols) + ' |')
                out.append('| ' + ' | '.join('---' for _ in col_starts) + ' |')
                i += 1
                while i < len(lines) and lines[i].strip() and not lines[i].strip().startswith(':'):
                    out.append('| ' + ' | '.join(c or ' ' for c in _simple_table_cols(lines[i], col_starts)) + ' |')
                    i += 1
                # Skip blank lines before caption
                while i < len(lines) and not lines[i].strip():
                    i += 1
                if i < len(lines) and lines[i].strip().startswith(':'):
                    out.append('')
                    out.append(lines[i].strip())
                    i += 1
                elif i < len(lines):
                    out.append('')          # no caption: the next paragraph keeps its blank line
                continue
        out.append(line)
        i += 1
    return '\n'.join(out)

def fix_paper_markdown(md, latex=False):
    """Sanitise pandoc markdown output for Obsidian compatibility.
    latex: the markdown comes from LaTeX source, so an image's alt text is the figure caption."""
    # Code fences with pandoc attributes (``` {.c language="c"}) -> ``` c
    md = re.sub(r'^([ \t]*`{3,})[ \t]*\{\.([\w+#-]+)[^}\n]*\}[ \t]*$', r'\1 \2', md, flags=re.MULTILINE)
    # 0. Convert standalone $\eqref{label}$ / $\ref{label}$ to plain (label) —
    #    Obsidian MathJax does not support \eqref and renders (???)
    md = re.sub(r'\$\\(?:eqref|ref)\{([^}]+)\}\$', r'(\1)', md)
    # 0b. Replace unsupported MathJax commands with supported equivalents
    _MATH_CMD_REMAP = {
        r'\bm{':         r'\boldsymbol{',    # bm package bold → boldsymbol
        r'\mathbbm{':    r'\mathbb{',        # bbm package → standard blackboard bold
        r'\underbracket': r'\underbrace',    # mathtools → standard
        r'\overbracket':  r'\overbrace',     # mathtools → standard
    }
    for bad, good in _MATH_CMD_REMAP.items():
        md = md.replace(bad, good)
    # \bm\cmd (no braces) → \boldsymbol{\cmd}
    md = re.sub(r'\\bm(\\[a-zA-Z]+)', r'\\boldsymbol{\1}', md)

    # 1. Normalise LaTeX math delimiters: \[...\] → $$...$$ and \(...\) → $...$
    md = re.sub(r'\\\[\s*\n(.*?)\n\s*\\\]', lambda m: f'$$\n{m.group(1)}\n$$', md, flags=re.DOTALL)
    md = re.sub(r'\\\[(.*?)\\\]', r'$$\1$$', md, flags=re.DOTALL)
    md = re.sub(r'\\\((.*?)\\\)', r'$\1$', md)

    # 2a. Clean equation-ref links before display math isolation: [$$label$$](#ref) → (label)
    md = re.sub(r'\[\$\$([^$]+)\$\$\]\(#[^)]*\)', r'(\1)', md)
    # 2b. Strip internal cross-ref links: [text](#anchor) → text
    md = re.sub(r'\[([^\]]*)\]\(#[^)]*\)', r'\1', md)
    # 2c. Clean pandoc citation blocks: strip @ signs, replace ; with ,
    # [@Key] → [Key], [@K1; @K2; @K3] → [K1, K2, K3]
    def _clean_citation(m):
        inner = m.group(1)
        inner = inner.replace('@', '').replace(';', ',')
        inner = re.sub(r',\s*,', ',', inner)  # collapse double commas
        return '[' + re.sub(r'\s+', ' ', inner).strip(', ') + ']'
    md = re.sub(r'\[(@[^\]]+)\]', _clean_citation, md)
    # 2d. Citation comma: [12 Theorem 4.1] → [12, Theorem 4.1]
    md = re.sub(r'\[(\d+)\s+([A-Za-z])', r'[\1, \2', md)

    # 2. Strip pandoc label/anchor constructs not supported by Obsidian
    # []{#label}, []{#label label="..."}, <span ...></span>
    md = re.sub(r'\[\]\{[^}]*\}', '', md)
    md = re.sub(r'<span[^>]*></span>', '', md)
    # Strip {#id} attributes from headings: ## Heading {#s:intro} → ## Heading
    md = re.sub(r'^(#{1,6}.*?)\s*\{#[^}]*\}\s*$', r'\1', md, flags=re.MULTILINE)

    # 3. Strip cross-reference HTML links, keeping inner text: <a href="..." ...>text</a>
    md = re.sub(r'<a\s[^>]*>(.*?)</a>', r'\1', md, flags=re.DOTALL)
    # Strip pandoc link attribute blocks: [text](url){reference-type="..." ...} → [text](url)
    md = re.sub(r'(\[[^\]]*\]\([^)]*\))\{[^}]*reference-type[^}]*\}', r'\1', md)
    # Strip bare {reference-type="..."} attribute blocks on plain text
    md = re.sub(r'\{[^}]*reference-type[^}]*\}', '', md)

    # 4. Convert <figure> blocks to markdown images with captions
    # pandoc writes bitmap figures as <img> and PDF/EPS figures as <embed>; a figure made of
    # sub-figures has several. All become images, the caption goes below them as text, because
    # Obsidian doesn't show alt text. The numbered captions are kept, as a block can hold two
    # figures side by side; without numbers the last <figcaption> is the main one.
    _fig_src = r'<(?:img|embed)[^>]+src=["\']([^"\']+)["\']'
    def _caption_md(text):
        return re.sub(r'^Figure (\d+)\.', r'**Figure \1.**', text.strip())
    def _caption_text(raw):
        # MathML holds the rendered formula and its LaTeX: keep only the LaTeX
        raw = re.sub(r'<math\b.*?<annotation[^>]*>(.*?)</annotation>.*?</math>', r'$\1$', raw, flags=re.DOTALL)
        return html.unescape(re.sub(r'<[^>]+>', '', raw)).strip()
    def _figure_to_md(m):
        block = m.group(0)
        srcs = re.findall(_fig_src, block)
        caps = [_caption_text(c) for c in re.findall(r'<figcaption>(.*?)</figcaption>', block, re.DOTALL)]
        captions = [_caption_md(c) for c in ([c for c in caps if re.match(r'Figure \d+\.', c)] or caps[-1:])]
        images = '\n'.join(f'![]({s})' for s in srcs)
        found = [s for s in srcs if _FIGURE_LABELS.get(s.strip())]
        text = figure_text_callout([(f'({chr(97 + srcs.index(s))})' if len(srcs) > 1 else '', _FIGURE_LABELS[s.strip()])
                                    for s in found]) if latex else ''
        data = '\n\n'.join(figure_data_callout(_FIGURE_DATA.get(s.strip()))
                             for s in srcs if _FIGURE_DATA.get(s.strip())) if latex else ''
        return '\n' + '\n\n'.join(x for x in [images, *captions, text, data] if x) + '\n'
    md = re.sub(r'<figure[^>]*>.*?</figure>', _figure_to_md, md, flags=re.DOTALL)
    if latex:
        def _image_md(m):
            src = m.group(2).strip()
            extra = [figure_text_callout([('', _FIGURE_LABELS[src])]) if _FIGURE_LABELS.get(src) else '',
                     figure_data_callout(_FIGURE_DATA.get(src))]
            return '\n\n'.join(x for x in [f'![]({m.group(2)})', _caption_md(m.group(1)), *extra] if x)
        md = re.sub(r'^!\[(.+)\]\(([^)\n]+)\)(?:\{[^}\n]*\})?[ \t]*$', _image_md, md, flags=re.MULTILINE)
    # Pandoc attributes after an image: ![](a.png){#fig:a width="\\linewidth"}
    md = re.sub(r'(!\[[^\n]*?\]\([^)\n]*\))\{[^}\n]*\}', r'\1', md)
    # Stray <embed> outside a <figure> (e.g. a PDF figure inside a table)
    md = re.sub(r'<embed[^>]+src=["\']([^"\']+)["\'][^>]*/?>', r'\n![](\1)\n', md)

    # 5. Clean and isolate $$...$$ display math blocks
    # Multi-line environments need an aligned/gathered wrapper to render in Obsidian MathJax.
    # equation: strip (single-line, no alignment markers). Others: remap to aligned equivalent.
    _MATH_ENV_REMAP = {
        'align': 'aligned', 'eqnarray': 'aligned', 'flalign': 'aligned', 'alignat': 'aligned',
        'gather': 'gathered', 'multline': 'aligned',
    }
    def _isolate_display_math(m):
        inner = m.group(1)
        inner = re.sub(r'\\begin\{equation\}', '', inner)
        inner = re.sub(r'\\end\{equation\}', '', inner)
        for env, repl in _MATH_ENV_REMAP.items():
            inner = re.sub(r'\\begin\{' + env + r'\}', r'\\begin{' + repl + '}', inner)
            inner = re.sub(r'\\end\{' + env + r'\}', r'\\end{' + repl + '}', inner)
        inner = re.sub(r'\\nonumber\b\s*', '', inner)  # not needed without numbering
        inner = re.sub(r'\\label\{[^}]*\}', '', inner)
        inner = re.sub(r'^\s*\\quad\s*', '', inner, flags=re.MULTILINE)
        return f'\n$$\n{inner.strip()}\n$$\n'
    md = re.sub(r'\$\$(.+?)\$\$', _isolate_display_math, md, flags=re.DOTALL)

    # 5b. Unwrap ::: fenced divs that have only an ID (e.g. table/figure wrappers).
    # These have no class so _fenced_div_to_bold won't match them; just strip the delimiters.
    md = re.sub(r'^:{3,}\s*\{#[^}]+\}\s*\n(.*?)^:{3,}\s*$',
                lambda m: m.group(1).rstrip('\n'), md, flags=re.MULTILINE | re.DOTALL)

    # 5c. Convert pandoc ::: fenced divs (theorem environments) to bold-label format.
    # Done after display math isolation so $$-blocks inside theorem environments render correctly.
    # For proof: content already starts with "*Proof.*" — just unwrap.
    # For all others: prepend bold label.
    _DIV_LABELS = {
        'theorem': 'Theorem', 'lemma': 'Lemma', 'corollary': 'Corollary',
        'proposition': 'Proposition', 'definition': 'Definition', 'remark': 'Remark',
        'example': 'Example', 'conjecture': 'Conjecture', 'proof': None,
    }
    def _fenced_div_to_bold(m):
        class_name = (m.group(1) or m.group(2) or '').strip().lower()
        content_inner = m.group(3).strip()
        # Special case: bibliography — emit as # References with [N] numbered items
        if class_name == 'thebibliography':
            body = re.sub(r'^\d+\s*\n+', '', content_inner)  # strip leading arg (e.g. "10")
            paras = [p.strip() for p in re.split(r'\n\n+', body) if p.strip()]
            numbered = '\n\n'.join(f'[{i + 1}] {p}' for i, p in enumerate(paras))
            return '# References\n\n' + numbered
        label = _DIV_LABELS.get(class_name, class_name.title())
        if label is None:  # proof — content already begins with "*Proof.*"
            return content_inner
        # Extract injected \textbf{N} theorem number if present (no brackets)
        num_m = re.match(r'\*\*(\d+(?:\.\d+)*)\*\*\s*', content_inner)
        if num_m:
            num = num_m.group(1)
            content_inner = content_inner[num_m.end():]
            return f'**{label} {num}.** {content_inner}'
        return f'**{label}.** {content_inner}'
    md = re.sub(
        r'^:{3,}\s*(?:\{[^}]*\.(\w+)[^}]*\}|(\w+))\s*\n(.*?)^:{3,}\s*$',
        _fenced_div_to_bold, md, flags=re.MULTILINE | re.DOTALL)

    # 6. Fix specific KaTeX-incompatible commands (from markxiv)
    md = re.sub(r'(\\mathcal\{[^}]*\})\{', r'\1_{', md)
    md = re.sub(r'\\textsc\{([^}]*)\}', r'\\textbf{\1}', md)
    md = re.sub(r'\\mathbbm\{([^}]*)\}', r'\\mathbb{\1}', md)

    # 7. Strip remaining HTML tags (preserve math blocks verbatim)
    md = _strip_html_preserve_math(md)

    # 8. Convert pandoc simple tables to pipe tables for reliable Obsidian rendering
    md = _convert_simple_tables(md)

    # 8.5. Re-number table captions (pandoc drops LaTeX counter; `: text` follows tables)
    def _renumber_captions(md):
        table_n = 0
        lines = md.split('\n')
        result = []
        for line in lines:
            m = re.match(r'^:\s+(.+)', line)
            if m:
                j = len(result) - 1
                while j >= 0 and not result[j].strip():
                    j -= 1
                if j >= 0 and result[j].lstrip().startswith('|'):
                    table_n += 1
                    text = re.sub(r'\s*\{#[^}]*\}\s*$', '', m.group(1))   # pandoc's {#tab:label}
                    result.append(f'**Table {table_n}.** {text}')
                    continue
            result.append(line)
        return '\n'.join(result)

    md = _renumber_captions(md)

    # 9. Collapse runs of 3+ blank lines to 2
    md = re.sub(r'\n{3,}', '\n\n', md)

    return md

def _extract_paper_keywords(content):
    """Extract and remove a keywords section from paper content.
    Returns (cleaned_content, keywords_list).

    Handles:
    - Heading style:  ## Keywords\\n\\nword1\\n\\nword2  (keywords one per paragraph)
    - Inline label:   Keywords: word1, word2            (plain, bold **, or italic *)
    The label may or may not have a trailing colon, and may or may not be wrapped in
    * or ** markers. Everything up to end-of-line is taken as the keyword list.
    """
    keywords = []

    # 1. Heading style: ## Keywords / ### Key Words (optional colon after label)
    kw_m = re.search(
        r'^#{1,4}\s+[Kk]ey\s*[Ww]ords?:?\s*\n+(.*?)(?=\n#{1,4}\s|\Z)',
        content, re.DOTALL | re.MULTILINE
    )
    if kw_m:
        kw_text = kw_m.group(1).strip()
        # Keywords may be comma-separated on one line, or one per paragraph
        for kw in re.split(r'[,;·•\n]+', kw_text):
            kw = re.sub(r'\*+', '', kw).strip()
            if kw and len(kw) < 60:
                keywords.append(kw)
    else:
        # 2. Inline label: plain / *italic* / **bold** — colon inside or after markers optional
        #    e.g. "Keywords: ..."  "*Key words:* ..."  "**Keywords** ..."
        kw_m = re.search(
            r'^\*{0,2}[Kk]ey\s*[Ww]ords?:?\*{0,2}:?\s+([^\n]+)',
            content, re.MULTILINE
        )
        if kw_m:
            kw_text = kw_m.group(1).strip()
            for kw in re.split(r'[,;·•]', kw_text):
                kw = re.sub(r'\*+', '', kw).strip()
                if kw and len(kw) < 60:
                    keywords.append(kw)

    if kw_m:
        content = content[:kw_m.start()] + content[kw_m.end():]
        content = re.sub(r'\n{3,}', '\n\n', content).strip()
    return content, keywords


def _fix_paper_structure(content, title='', authors=None, ai_paragraphs=False):
    """Fix common structural issues in publisher-formatted (PDF-converted) papers:
    - Strip content before the paper title (publisher headers, logos, etc.)
    - Remove duplicate title headings
    - Normalise abstract heading to ## Abstract and move it to the top
    Returns cleaned content."""
    # 0. Strip publisher preamble (headers, logos, author affiliations, download links, etc.)
    #    Preferred anchor: the Abstract heading — it's the cleanest entry point and naturally
    #    skips all the noise that appears between the title and the body of the paper.
    #    Fallback: search for the paper title, then first author name.
    #    Only an anchor near the start counts: the title can recur at the end (a reference to the
    #    author's thesis of the same name), and cutting there would drop the whole paper.
    near_start = max(5000, len(content) * 0.15)
    anchor = None
    abs_m = re.search(r'^#{1,4}\s+\*{0,3}Abstract\*{0,3}\s*$', content, re.IGNORECASE | re.MULTILINE)
    if abs_m and abs_m.start() <= near_start:
        anchor = abs_m.start()
    else:
        needles = ([title] if title else []) + ([authors[0]] if authors else [])
        for needle in needles:
            m = re.search(r'\s+'.join(map(re.escape, needle.split())), content, re.IGNORECASE)
            if m and m.start() <= near_start:
                anchor = content.rfind('\n', 0, m.start()) + 1
                break
    if anchor:
        content = content[anchor:]

    # 1. Move AI-generated body paragraphs between images and their real captions into the
    #    image alt-text. Datalab/marker emits AI descriptions both as alt-text AND as a
    #    following body paragraph (which may differ). We merge both into the alt-text so the
    #    AI still has full context while keeping the note body clean for human readers.
    #    Format: "Description 1: {original alt} | Description 2: {body text}"
    #    Datalab only: marker and LaTeX output have no AI paragraphs, so text between an image
    #    and its caption is real body text (e.g. a paragraph continued after a page break).
    lines = content.split('\n')
    # Shared vocabulary for figure/table label terms.
    # Require bold markers (**) before the label — Datalab always bolds real captions;
    # plain-text "Figure 2: ..." lines are AI duplicates and must not be treated as captions.
    _cap_vocab  = r'fig(?:ure)?|tab(?:le)?|sch(?:eme)?|pl(?:ate)?|chart|diag(?:ram)?|panel|appendix|app'
    caption_re  = re.compile(rf'(?mi)^\W*\*+(?:{_cap_vocab})\.?\s*\d')
    # Strip a leading bold caption label (e.g. "**Fig. 2.**") from the start of a line.
    cap_label_re = re.compile(rf'^\W*\*+(?:{_cap_vocab})[\w.\s]*?\*+\s*', re.IGNORECASE)
    line_updates  = {}   # line index -> replacement string
    lines_to_remove = set()
    img_re = re.compile(r'^(!\[)(.*?)(\]\([^)]+\))\s*$')
    for i, line in enumerate(lines):
        img_m = img_re.match(line) if ai_paragraphs else None
        if not img_m:
            continue
        # Find the first bolded real caption within 15 lines, before the next image
        cap_idx = None
        for j in range(i + 1, min(i + 16, len(lines))):
            if img_re.match(lines[j]):
                break
            if caption_re.search(lines[j]):
                cap_idx = j
                break
        if cap_idx is None:
            continue
        # Collect all non-empty lines between image and caption (AI-generated; remove from body).
        body_lines   = [lines[j].strip() for j in range(i + 1, cap_idx) if lines[j].strip()]
        body_indices = [j                for j in range(i + 1, cap_idx) if lines[j].strip()]
        # Also include the real caption text in the alt-text (keep it in the body too).
        # Strip the leading bold figure label (e.g. "**Fig. 2.**") — just keep the description.
        cap_text = cap_label_re.sub('', lines[cap_idx].strip()).strip()
        # Merge all sources: original alt-text + AI body paragraphs + real caption.
        # Deduplicate by normalised content (backslash escapes stripped for comparison).
        orig_alt  = img_m.group(2).strip()
        all_descs = ([orig_alt] if orig_alt else []) + body_lines + [cap_text]
        seen_norm = set()
        unique    = []
        for desc in all_descs:
            norm = re.sub(r'\\(.)', r'\1', desc)
            if norm not in seen_norm:
                seen_norm.add(norm)
                unique.append(desc)
        if len(unique) > 1:
            parts   = [f'Description {n}: {desc}' for n, desc in enumerate(unique, start=1)]
            new_alt = ' | '.join(parts)
            line_updates[i] = f'{img_m.group(1)}{new_alt}{img_m.group(3)}'
        for j in body_indices:
            lines_to_remove.add(j)
    if line_updates or lines_to_remove:
        content = '\n'.join(
            line_updates.get(i, l)
            for i, l in enumerate(lines)
            if i not in lines_to_remove
        )

    # 2. Remove duplicate title headings (any level, case-insensitive).
    #    Strip markdown bold/italic markers before comparing so "# **Title**" matches "Title".
    if title:
        _strip_md = lambda t: re.sub(r'[*_`]', '', t)
        title_norm = re.sub(r'\s+', ' ', _strip_md(title).strip().lower())
        def _drop_dup_title(m):
            heading_text = re.sub(r'\s+', ' ', _strip_md(m.group(1)).strip().lower())
            return '' if heading_text == title_norm else m.group(0)
        content = re.sub(r'^#{1,4}\s+(.+?)\s*$', _drop_dup_title, content, flags=re.MULTILINE)

    # 3. Normalise abstract heading and move it to the top of the content
    abs_m = re.search(
        r'^(#{1,4})\s+\*{0,3}Abstract\*{0,3}\s*\n+(.*?)(?=\n#{1,4}\s|\Z)',
        content, re.DOTALL | re.MULTILINE | re.IGNORECASE
    )
    if abs_m:
        abstract_body = abs_m.group(2).strip()
        abstract_section = f'## Abstract\n\n{abstract_body}'
        content = content[:abs_m.start()] + content[abs_m.end():]
        content = abstract_section + '\n\n' + content.lstrip('\n')

    return re.sub(r'\n{3,}', '\n\n', content).strip()


_HTML_TAG = re.compile(r'</?[a-zA-Z!][^<>]*>')
_AUTOLINK = re.compile(r'<(?:https?|ftp)://[^\s<>]+>|<mailto:[^\s<>]+>')


def _strip_html_preserve_math(text):
    """Strip HTML tags while leaving $...$ and $$...$$ content, code blocks and `inline code` untouched
    (#include <mpfr.h>, vector<int> are code, not tags)."""
    result = []
    i = 0
    while i < len(text):
        # Preserve ``` code blocks (to the closing fence line) and `inline code`
        if text.startswith('```', i) and (i == 0 or text[i - 1] == '\n'):
            close = text.find('\n```', i + 3)
            end = text.find('\n', close + 4) if close != -1 else -1
            end = len(text) if end == -1 else end
            result.append(text[i:end])
            i = end
        elif text[i] == '`' and (end := text.find('`', i + 1)) != -1 and '\n' not in text[i:end]:
            result.append(text[i:end + 1])
            i = end + 1
        # Preserve $$...$$
        elif text[i:i+2] == '$$':
            end = text.find('$$', i + 2)
            if end == -1:
                result.append(text[i:])
                break
            result.append(text[i:end + 2])
            i = end + 2
        # Preserve $...$
        elif text[i] == '$':
            end = text.find('$', i + 1)
            if end == -1:
                result.append(text[i:])
                break
            result.append(text[i:end + 1])
            i = end + 1
        # Keep autolinks (pandoc writes \url{…} as <http://…>)
        elif text[i] == '<' and (link := _AUTOLINK.match(text, i)):
            result.append(link.group())
            i = link.end()
        # Strip HTML tags (a real tag only: "<90% error ... >1000" is text)
        elif text[i] == '<' and (tag := _HTML_TAG.match(text, i)):
            i = tag.end()
        else:
            result.append(text[i])
            i += 1
    return ''.join(result)

# Text Obsidian shows as is: frontmatter, code, math, autolinks, escaped '\<', HTML tables and <pre> blocks
# (markdown inside an HTML block isn't rendered, and tables with merged cells have no markdown form)
_MD_KEEP = re.compile(r'\A---\n[\s\S]*?\n---\n|^(```|~~~)[^\n]*\n[\s\S]*?^\1[ \t]*$|`[^`\n]+`|\$\$[\s\S]*?\$\$'
                      r'|\$[^$\n]+\$|<(?:https?|ftp)://[^\s<>]+>|<mailto:[^\s<>]+>|\\<'
                      r'|<table\b[\s\S]*?</table>|<pre\b[\s\S]*?</pre>', re.M | re.I)
_SPAN = r'((?:(?!\n\s*\n)[\s\S])*?)'    # tag content: within one paragraph
_INLINE_MD = [(re.compile(rf'<(b|strong)\b[^>]*>{_SPAN}</\1>', re.I), '**'),
              (re.compile(rf'<(i|em|cite)\b[^>]*>{_SPAN}</\1>', re.I), '*'),
              (re.compile(rf'<(del|s|strike)\b[^>]*>{_SPAN}</\1>', re.I), '~~'),
              (re.compile(rf'<(mark)\b[^>]*>{_SPAN}</\1>', re.I), '==')]
# Tags markdown has no form for: kept as HTML (Obsidian renders them)
_HTML_KEEP = {'br', 'sup', 'sub', 'u', 'ins', 'kbd', 'code', 'img', 'video', 'audio', 'iframe', 'source', 'details',
              'summary', 'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'col', 'colgroup', 'caption',
              'abbr', 'q', 'figure', 'figcaption', 'ul', 'ol', 'li', 'dl', 'dt', 'dd', 'blockquote', 'pre', 'hr'}
# Tags without meaning in a note: dropped, their text kept
_HTML_DROP = {'span', 'small', 'big', 'font', 'div', 'center', 'section', 'article', 'header', 'footer', 'main',
              'nav', 'aside', 'tt', 'var', 'wbr', 'nobr', 'tabs',
              'form', 'input', 'button', 'select', 'option', 'textarea', 'label',   # a page's form fields
              'p', 'a', 'b', 'strong', 'i', 'em', 'cite', 'del', 's', 'strike', 'mark',   # left unpaired
              'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}


def _md_wrap(inner, mark):
    """inner wrapped in mark (**, *, ~~, ==), with edge spaces moved outside: '<b>Note: </b>' → '**Note:** '."""
    core = inner.strip()
    if not core:
        return inner
    lead, trail = inner[:len(inner) - len(inner.lstrip())], inner[len(inner.rstrip()):]
    if mark[0] == '*':    # a '*' at the edge would merge with the mark: '<b>*</b>' → '**\***'
        core = re.sub(r'^\*|(?<!\\)\*$', r'\\*', core)
    if core.endswith('\\') and not core.endswith('\\\\'):
        core += '\\'     # a backslash at the end would escape the mark: '<b>\</b>' → '**\\**'
    return f'{lead}{mark}{core}{mark}{trail}'


def _md_code(inner, in_table):
    text = html.unescape(re.sub(r'<[^>]+>', '', inner))
    tick = '``' if '`' in text else '`'
    pad = ' ' if tick == '``' else ''
    if in_table and '|' in text:     # Obsidian shows '\|' inside code in a table: only HTML can write it
        return '<code>' + html.escape(text).replace('|', '&#124;') + '</code>'
    return f'{tick}{pad}{text}{pad}{tick}'


def _md_link(m):
    href, text = html.unescape(m.group(1) or ''), m.group(2)
    if not text.strip():
        return ''
    if not re.match(r'(?:https?|ftp|mailto):', href):    # '#', relative and script links don't work in a note
        return text
    return f'[{text}]({href.replace(" ", "%20").replace(")", "%29")})'


def _md_unknown_tag(m):
    """A tag no browser knows (<figi>, <recur>, <space>): Obsidian would hide it and the text after it,
    so it is escaped. Docusaurus <TabItem label="Python"> becomes a bold label, <Tabs> goes."""
    name = m.group(2).lower()
    if name in _HTML_KEEP:
        return m.group()
    if name in _HTML_DROP:
        return ''
    if name == 'tabitem':
        label = re.search(r'\blabel="([^"]*)"', m.group())
        return f'**{label.group(1)}**' if label and not m.group(1) else ''
    return '\\' + m.group()


def _html_to_md_text(text, in_table):
    if in_table:    # paragraphs and list items in a cell: one line each
        text = re.sub(r'(?<=\S)\s*</p>\s*<p\b[^>]*>\s*(?=\S)', '<br>', text, flags=re.I)
        text = re.sub(r'\s*<li\b[^>]*>\s*', '<br>• ', text, flags=re.I)
        text = re.sub(r'\s*</li>\s*|\s*</?[uo]l\b[^>]*>\s*(?=\S)', ' ', text, flags=re.I)
        text = re.sub(r'\s*</?[uo]l\b[^>]*>', '', text, flags=re.I)
        text = re.sub(r'(?:\s*<br\s*/?>\s*){2,}', '<br>', text, flags=re.I)     # no empty lines in a cell
        text = re.sub(r' +(?=<br>)|(?<=<br>) +', '', text)
        text = re.sub(r'(?<=\|)\s*<br>(?=•)', ' ', text)     # a cell that starts with its list
    for _ in range(4):    # nested tags (<em><strong>…</strong></em>) take a round each
        before = text
        text = re.sub(r'<code\b[^>]*>((?:(?!&#124;)[^\n])*?)</code>', lambda m: _md_code(m.group(1), in_table), text, flags=re.I)
        for rx, mark in _INLINE_MD:
            text = rx.sub(lambda m: _md_wrap(m.group(2), mark), text)
        text = re.sub(rf'<a\b[^>]*?(?:\bhref="([^"]*)"[^>]*)?>{_SPAN}</a>', _md_link, text, flags=re.I)
        if text == before:
            break
    return re.sub(r'<(/?)([a-zA-Z][\w-]*)\b[^<>\n]*>', _md_unknown_tag, text)


def markdown_for_html(note):
    """HTML that markdown can write as markdown: <b>/<strong> → **, <i>/<em> → *, <code> → `…`, <a href> →
    [text](url), <del> → ~~, <mark> → ==, <hN> lines → headings, <p> lines → paragraphs; wrappers such as
    <span> and <small> dropped; unknown tags escaped; HTML tables → markdown tables. Leaves code, math,
    tables inside a table and tags without a markdown form (<sup>, <sub>, <u>, <br> in table cells) as they are."""
    # A tag around a lone backslash ('<b>\\</b>' in an ASCII table) would read as an escaped '<'
    note = re.sub(r'<(b|strong|i|em|code)>\\</\1>', lambda m: '`\\`' if m.group(1) == 'code' else '**\\\\**', note)
    note = ''.join(part if part.startswith(('```', '~~~')) else fold_spilled_rows(fix_nested_tables(part))
                   for part in re.split(r'(?ms)(^(?:```|~~~)[^\n]*\n.*?^(?:```|~~~)[ \t]*$)', note))
    out, pos = [], 0
    for keep in _MD_KEEP.finditer(note):
        out.append(_html_to_md_part(note[pos:keep.start()]))
        block = keep.group()
        if block[:6].lower() == '<table' and not note[note.rfind('\n', 0, keep.start()) + 1:keep.start()].strip():
            block = _html_table_to_md(block)
        out.append(block)
        pos = keep.end()
    out.append(_html_to_md_part(note[pos:]))
    return ''.join(out)


_CONTENTS_HEADING = re.compile(r'^(#{1,6})[ \t]+\**[ \t]*(table[ \t]+of[ \t]+contents|contents|list[ \t]+of[ \t]+(?:tables|figures))'
                               r'[ \t]*\**[ \t]*$', re.I | re.M)
_DOT_LEADER = re.compile(r'(?:\.[ \t]?){4,}|…{2,}')
_PAGE_NUMBER = re.compile(r'\d{1,4}|[ivxlc]{1,7}|inside (?:front|back) cover', re.I)


def _contents_entry(line):
    """True for a line of a printed table of contents: a dot leader, or a table row ending in a page number."""
    line = line.strip().lstrip('>').strip()
    if _DOT_LEADER.search(line):
        return True
    if line.startswith('|'):
        cells = [re.sub(r'[*\s.]+$|^[*\s]+', '', c) for c in _md_cells(line)]
        cells = [c for c in cells if c]
        # the page number in its own cell, or glued on ('Text Editor .<br>56')
        return bool(cells) and bool(_PAGE_NUMBER.fullmatch(cells[-1]) or re.search(r'(?:\s\.|<br>)\s*\d{1,4}$', cells[-1]))
    return False


def drop_printed_contents(md):
    """Remove the document's printed table of contents (and lists of tables and figures): the note has its
    own Index. A section under a Contents heading goes when most of its lines are entries (a page number
    or dot leader) and none links into the note (a contents someone made by hand stays); a table without
    such a heading only when most of its rows have dot leaders. The Index loses its link to the heading."""
    gone = []

    def section(m):
        """The contents right under the heading: its table (or run of dot-leader lines), not what follows."""
        body = m.group(3)
        if '[[' in body:
            return m.group()
        lines = body.split('\n')
        k = 0
        while k < len(lines) and re.fullmatch(r'\s*(?:---|\**page\**)?\s*', lines[k], re.I):
            k += 1
        def block(start):
            """The table or entry lines from start, and whether they read as contents."""
            end = start
            while end < len(lines) and lines[end].strip() and (lines[end].lstrip().startswith('|') or _contents_entry(lines[end])):
                end += 1
            rows = [l for l in lines[start:end] if not re.fullmatch(r'\s*\|[\s|:-]*', l)]
            return end, rows, bool(rows) and sum(map(_contents_entry, rows)) >= 0.7 * len(rows)
        end, entries, is_contents = block(k)
        if entries and not is_contents:
            return m.group()
        while entries:                             # more pieces after a page break
            nxt = end
            while nxt < len(lines) and not lines[nxt].strip():
                nxt += 1
            more_end, more, more_contents = block(nxt)
            if not (more and more_contents):
                break
            end = more_end
        if not entries and ''.join(lines[k:]).strip():
            return m.group()                       # a heading named Contents over other text
        gone.append(m.group(1).lstrip('#').strip(' \t*'))
        return '\n'.join(lines[end:]).lstrip('\n')
    md = re.sub(r'^((#{1,6})[ \t]+.*)\n([\s\S]*?)(?=^#{1,6}[ \t]|\Z)',
                lambda m: section(m) if _CONTENTS_HEADING.fullmatch(m.group(1)) else m.group(), md, flags=re.M)

    def table(m):
        rows = [l for l in m.group().split('\n') if not re.fullmatch(r'\s*\|[\s|:-]*', l)]
        dotted = sum(bool(_DOT_LEADER.search(r)) for r in rows)
        return '' if len(rows) >= 3 and '[[' not in m.group() and dotted >= 0.7 * len(rows) else m.group()
    md = re.sub(r'(?m)^[ \t]*\|.*(?:\n[ \t]*\|.*)*\n?', table, md)
    for title in gone:     # its line in the Index callout
        md = re.sub(rf'^>?[ \t]*-[ \t]+\[\[#\**{re.escape(clean_heading_text(title))}\**(?:\|[^\]]*)?\]\][ \t]*\n', '', md, flags=re.M | re.I)
    return md


_TABLE_IN_CELL = re.compile(r'<table\b[\s\S]*?</table>', re.I)


def _md_cells(row):
    """A markdown table row's cells (the outer pipes left out; '\\|' stays inside its cell)."""
    return [c.strip() for c in re.split(r'(?<!\\)\|', row.strip().strip('|'))]


def _plain(text):
    return re.sub(r'\W+', '', re.sub(r'<[^>]+>|\*+', '', text)).lower()


def fix_nested_tables(md):
    """Tables inside a markdown table cell (marker writes a field's code list so). Marker writes each one
    three times: as HTML in the cell, as extra cells after it, and as loose rows below. It becomes lines in
    the cell ('**A** – No change…'), the copies are removed and so are the columns only they used. A table
    inside such a table becomes lines first; stray table tags left by a broken conversion are dropped."""
    lines, out, i = md.split('\n'), [], 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not (line.lstrip().startswith('|') and _TABLE_IN_CELL.search(line)):
            out.append(line)
            continue
        while (deep := re.search(r'(<table\b[^>]*>(?:(?!</?table\b)[\s\S])*)(<table\b(?:(?!<table\b)[\s\S])*?</table>)', line, re.I)):
            rows = _html_table_rows(deep.group(2))
            line = line[:deep.start(2)] + '<br>'.join(' – '.join(c for c in r if c) for r in rows) + line[deep.end(2):]
        copies = []
        while (table := _TABLE_IN_CELL.search(line)):
            line, rows = _list_table_in_row(line, table)
            copies += [[_plain(c) for c in r if _plain(c)] for r in rows]
        line = re.sub(r'</t[dh]>\s*</tr>\s*<tr\b[^>]*>\s*<t[dh]\b[^>]*>', '<br>', line, flags=re.I)
        line = re.sub(r'</?(?:table|thead|tbody|tr|td|th)\b[^>]*>', '', line, flags=re.I)
        out.append('\ue011' + line)     # marks the table for _trim_table_columns
        # the copies as loose rows below
        while i < len(lines) and lines[i].lstrip().startswith('|') and copies:
            if [_plain(c) for c in _md_cells(lines[i]) if _plain(c)] != copies[0]:
                break
            copies.pop(0)
            i += 1
    md = '\n'.join(out)
    return _trim_table_columns(md).replace('\ue011', '') if '\ue011' in md else md


def _html_table_rows(table):
    rows = [[_html_cell_to_md(c.group(2)) for c in re.finditer(r'<(t[hd])\b[^>]*>([\s\S]*?)</\1>', tr.group(1), re.I)]
            for tr in re.finditer(r'<tr\b[^>]*>([\s\S]*?)</tr>', table, re.I)]
    return [r for r in rows if any(r)]


def _listed_rows(rows, header):
    """A small table as lines for one cell: '*Code – Value*', then '**A** – No change…'."""
    lines = [f'*{" – ".join(c for c in rows[0] if c)}*'] if header and rows else []
    for r in rows[1:] if header else rows:
        cells = [c for c in r if c]
        key = cells[0] if re.fullmatch(r'\*\*[^*]+\*\*', cells[0]) else f'**{cells[0]}**'   # already bold or not
        lines.append(f'{key} – ' + ' – '.join(cells[1:]) if len(cells) > 1 else ''.join(cells))
    return '<br>'.join(lines)


def fold_spilled_rows(md):
    """A field's code list that marker spilled into extra cells of the row (wider than the table's header),
    with the same list again as loose rows below: the list goes into the row's last column as lines and
    the loose rows go. Only when the rows below confirm it, so a table whose header is just short stays."""
    def table(m):
        lines = m.group().split('\n')
        head = _md_cells(lines[0])
        width = max((n for n, c in enumerate(head) if c), default=0) + 1     # its named columns
        out, i = [], 0
        while i < len(lines):
            cells = _md_cells(lines[i])
            extra = [c for c in cells[width:] if c]
            if i >= 2 and not any(cells):          # an empty row (a two-column page joined into one table)
                i += 1
                continue
            if (len(extra) >= 2 and i >= 2 and '<br>**' in cells[width - 1]
                    and all(_plain(c) in _plain(cells[width - 1]) for c in extra)):
                out.append('\ue011| ' + ' | '.join(cells[:width]) + ' |')     # a copy of the list the cell has
                i += 1
                continue
            if i < 2 or not extra:
                out.append(lines[i])
                i += 1
                continue
            below = [[c for c in _md_cells(l) if c] for l in lines[i + 1:]]
            w = len(below[0]) if below and below[0] else 0
            chunks = [extra[k:k + w] for k in range(0, len(extra), w)] if w else []
            n = 0
            while n < len(chunks) and n < len(below) and [_plain(c) for c in below[n]] == [_plain(c) for c in chunks[n]]:
                n += 1
            if not chunks or n < min(2, len(chunks)):
                out.append(lines[i])
                i += 1
                continue
            last = cells[width - 1]
            listed = _listed_rows(chunks, True)
            cells = cells[:width - 1] + ['<br>'.join(p for p in (re.sub(r'(?:<br>)+$', '', last), listed) if p)]
            out.append('\ue011| ' + ' | '.join(cells) + ' |')
            i += 1 + n
        return '\n'.join(out)
    md = re.sub(r'(?m)^\|.*(?:\n\|.*)*', table, md)
    return _compact_tables(_stacked_headers(_trim_table_columns(md, every=True).replace('\ue011', '')))


def _list_table_in_row(line, table):
    """The row with this table written as lines in its cell and the copy in the cells after it removed."""
    rows = _html_table_rows(table.group())
    listed = _listed_rows(rows, '<th' in table.group().lower())
    placeholder = '\ue010'
    cells = _md_cells(line[:table.start()] + placeholder + line[table.end():])
    k = next(n for n, c in enumerate(cells) if placeholder in c)
    before, after = cells[k].split(placeholder, 1)
    cells[k] = '<br>'.join(p for p in (_html_cell_to_md(before), listed, _html_cell_to_md(after)) if p)
    flat = [_plain(c) for r in rows for c in r if _plain(c)]
    j = k + 1
    while flat and j < len(cells) and (_plain(cells[j]) == flat[0] or not cells[j]):
        if cells[j]:
            flat.pop(0)
        j += 1
    if not flat:
        cells = cells[:k + 1] + cells[j:]
    return '| ' + ' | '.join(cells) + ' |', rows


def _stacked_headers(md):
    """A table whose header marker wrote over several rows: a group header ('TTE Field', '', 'Sales Condition
    Field', '') with the column names in the rows under it. Only rows that start empty, hold short labels and
    fill header cells that were empty count as header rows; they are joined per column ('TTE Field /
    611 Exemption / Level 1'), a group label only in the column marker put it in. Separator lines anywhere else than under the header go (they show as dashes)."""
    def table(m):
        lines = m.group().split('\n')
        sep = lambda l: all(re.fullmatch(r':?-{3,}:?', c) for c in _md_cells(l) if c) and '-' in l
        if len(lines) < 3 or not sep(lines[1]):
            return m.group()
        lines = lines[:2] + [l for l in lines[2:] if not sep(l)]
        head = _md_cells(lines[0])
        gaps = {n for n, c in enumerate(head) if not c and any(head[:n])}
        stacked, k = [], 2
        while k < len(lines) and gaps:
            cells = _md_cells(lines[k])
            filled = {n for n, c in enumerate(cells) if c}
            words = [c for c in cells if c and re.search(r'[A-Za-z]{3,}', re.sub(r'\$[^$]*\$', '', c))]
            if (cells[0] or not filled & gaps or any(len(c) > 40 or '<br>' in c for c in cells)
                    or len(words) * 2 < len(filled)                    # labels, not numbers or formulas
                    or any(re.match(r'\*\*[^*]{1,4}\*\*(?:\s|$)', c) for c in cells)):   # a bold code is data
                break
            stacked.append(cells)
            k += 1
        if not stacked:
            return '\n'.join(lines)
        width = max(len(head), *(len(r) for r in stacked))
        names = []                # a group label stays where marker put it: it centres it, so its span is unknown
        for n in range(width):
            label = head[n] if n < len(head) else ''
            below = [r[n] for r in stacked if n < len(r) and r[n]]
            names.append(' / '.join(dict.fromkeys(p for p in [label] + below if p)))
        sep_row = '| ' + ' | '.join(['---'] * width) + ' |'
        return '\n'.join(['| ' + ' | '.join(names) + ' |', sep_row] + lines[k:])
    return re.sub(r'(?m)^\|.*(?:\n\|.*)*', table, md)


def _compact_tables(md):
    """A table padded with long runs of spaces (one long cell pads the whole column) without its padding."""
    def table(m):
        if not re.search(r' {10,}\||-{12,}', m.group()):
            return m.group()
        out = []
        for line in m.group().split('\n'):
            cells = _md_cells(line)
            if all(re.fullmatch(r':?-+:?', c) for c in cells if c):
                cells = [(':' if c.startswith(':') else '') + '---' + (':' if c.endswith(':') and len(c) > 1 else '') for c in cells]
            out.append('| ' + ' | '.join(cells) + ' |')
        return '\n'.join(out)
    return re.sub(r'(?m)^\|.*(?:\n\|.*)*', table, md)


def _trim_table_columns(md, every=False):
    """Drop the columns no row uses: in the tables fix_nested_tables marked, or (every) in any table with
    a separator row, where marker left a header of empty columns."""
    def table(m):
        if '\ue011' not in m.group() and not (every and re.search(r'(?m)^\ue011?\|\s*:?-{3,}', m.group())):
            return m.group()
        rows = [_md_cells(l.replace('\ue011', '')) for l in m.group().split('\n')]
        sep = [n for n, r in enumerate(rows) if all(re.fullmatch(r':?-{3,}:?', c) for c in r if c)]
        used = max((max((n for n, c in enumerate(r) if c), default=0) for k, r in enumerate(rows) if k not in sep), default=0) + 1
        if all(len(r) <= used for r in rows):
            return m.group()
        if '\ue011' not in m.group() and len(rows[0]) - used < 2:    # not marker's run of empty columns
            return m.group()
        return '\n'.join('| ' + ' | '.join((r + [''] * used)[:used]) + ' |' for r in rows)
    return re.sub(r'(?m)^\ue011?\|.*(?:\n\ue011?\|.*)*', table, md)


def _html_cell_to_md(inner):
    """A table cell's HTML as one line of markdown: paragraphs and list items split by <br>."""
    inner = re.sub(r'</p>\s*<p\b[^>]*>|<br\s*/?>|</li>\s*', '<br>', inner, flags=re.I)
    inner = re.sub(r'<li\b[^>]*>', '• ', inner, flags=re.I)
    inner = re.sub(r'</?(?:p|ul|ol)\b[^>]*>', '', inner, flags=re.I)
    inner = _html_to_md_text(re.sub(r'\s+', ' ', inner), True)
    inner = re.sub(r'(?<!\\)\|', r'\\|', inner)
    return re.sub(r'^(?:\s*<br>)+|(?:<br>\s*)+$', '', inner).strip()


def _html_table_to_md(table):
    """An HTML table as a markdown table. Merged cells are split: the text stays in the first cell, the
    cells it covered are empty; header rows are joined per column ('Examples / Foreground'). A table
    holding another table stays HTML; an empty one is dropped."""
    if table.lower().count('<table') > 1:
        return table
    grid, head, carry = [], 0, {}     # carry: column → rows the cell above still covers
    for tr in re.finditer(r'<tr\b[^>]*>([\s\S]*?)</tr>', table, re.I):
        row, col = [], 0
        cells = list(re.finditer(r'<(t[hd])\b([^>]*)>([\s\S]*?)</\1>', tr.group(1), re.I))
        for cell in cells + [None]:
            while carry.get(col, 0):
                row.append(('', True))
                carry[col] -= 1
                col += 1
            if cell is None:
                break
            span = lambda name: int(m.group(1)) if (m := re.search(rf'{name}="?(\d+)', cell.group(2), re.I)) else 1
            text = _html_cell_to_md(cell.group(3))
            is_th = cell.group(1).lower() == 'th'
            for k in range(span('colspan')):
                row.append((text if k == 0 or (is_th and not grid) else '', is_th))   # a header over columns names each
                if span('rowspan') > 1:
                    carry[col] = span('rowspan') - 1
                col += 1
        if head == len(grid) and row and all(is_th for _, is_th in row) and ('<thead' in table.lower() or not grid):
            head += 1
        grid.append([text for text, _ in row])
    grid = [row for row in grid if any(row)]
    if not grid:
        return ''
    width = max(map(len, grid))
    grid = [row + [''] * (width - len(row)) for row in grid]
    head = max(1, min(head, len(grid) - 1) if len(grid) > 1 else 1)
    header = [' / '.join(dict.fromkeys(row[c] for row in grid[:head] if row[c])) for c in range(width)]
    lines = [header, ['---'] * width] + grid[head:]
    return '\n'.join('| ' + ' | '.join(row) + ' |' for row in lines)


def _md_callout(m):
    """<Callout dataType="warning">…</Callout> (Notion, ReadMe) as an Obsidian callout."""
    kind = re.search(r'(?:dataType|type|theme)\W+(\w+)', m.group(1))
    kind = kind.group(1).lower() if kind and kind.group(1).lower() != 'default' else 'note'
    body = re.sub(r'\n{3,}', '\n\n', m.group(2).strip())
    return f'> [!{kind}]\n' + '\n'.join(f'> {line}'.rstrip() for line in body.split('\n'))


def _html_to_md_part(text):
    text = re.sub(r'^([ \t]*)<h([1-6])\b[^>]*>(.*?)</h\2>[ \t]*$', lambda m: f'{m.group(1)}{"#" * int(m.group(2))} {m.group(3).strip()}',
                  text, flags=re.M | re.I)
    text = re.sub(r'^[ \t]*<p\b[^>]*>(.*?)</p>[ \t]*$', r'\1\n', text, flags=re.M | re.I)
    text = re.sub(r'^[ \t]*<Callout\b([^>]*)>\s*\n([\s\S]*?)\n[ \t]*</Callout>[ \t]*$', _md_callout, text, flags=re.M)
    # markdown table rows on their own ('|' in code must be escaped there), other text in runs
    runs = itertools.groupby(text.splitlines(keepends=True), key=lambda line: line.lstrip(' >').startswith('|'))
    return ''.join(_html_to_md_text(''.join(lines), in_table) for in_table, lines in runs)


FULLTEXT_MIN_WORDS = 1500   # a web page counts as a document's full text from this length on

# Links to a document's own full text on its landing page: "HTML", "Full text", "Plain Text"…
_FULLTEXT_LINK = re.compile(r'^(?:(?:compact |full |plain )?(?:html|text|txt)|full[ -]?text(?: \(?html\)?)?|'
                            r'read (?:online|full text)|view (?:full )?(?:text|html|article))$', re.I)


# ─── RFCs ─────────────────────────────────────────────────────────────────────
# RFC Editor HTML as markdown with its links. Older RFCs (before ~8650) are the text version in
# <pre> blocks with links added; newer ones (xml2rfc v3) are real HTML. Internal links travel as
# _LINK tokens (target, text) until the headings they point to are known.

_RFC_HTML = 'https://www.rfc-editor.org/rfc/rfc{}.html'
_LINK = re.compile('\ue000([^\ue001]*)\ue001([^\ue002]*)\ue002')
# Closing sections that some RFCs indent like body text (inside an appendix), so they aren't found by position
_RFC_END_HEADING = re.compile(r"(?:authors?|editors?|contributors?)'? addresse?s?|acknowledge?ments|contributors|"
                              r"full copyright statement|intellectual property", re.IGNORECASE)
# A line of program code (RFCs print their reference code at column 0, body text is indented 3)
_RFC_CODE = re.compile(r'^\s*(?:#\s*(?:include|define|undef|if|ifdef|ifndef|elif|else|endif|pragma)\b|/\*|\*/|\*(?:\s|$)|//|[{}]'
                       r'|.*[;{}]\s*(?:/\*.*\*/)?$|.*\*/$)')
# A line that starts a stretch of code (stricter: prose can end in ';' too)
_RFC_CODE_START = re.compile(r'^\s*(?:#\s*(?:include|define|undef|if|ifdef|ifndef|pragma)\b|/\*|//|[{}]\s*$|.*[=(].*;\s*(?:/\*.*\*/)?$)')
_RFC_LIST = re.compile(r'^(o|\*|-|\+|\(\w{1,4}(?:\.\w{1,3})*\)|\w{1,3}[.)]|\[[\w][\w.+-]*\])(\s+)(?=\S)')


def _rfc_md_escape(text):
    """Escape what markdown would read as formatting in RFC prose."""
    text = re.sub(r'([\\`*\[\]])', r'\\\1', text)
    text = re.sub(r'(?<!\w)_|_(?!\w)', r'\\_', text)     # an underscore inside a word is never emphasis
    return re.sub(r'<(?=[A-Za-z/!])', r'\\<', text)


def _rfc_link(href, text, number, headings, refs):
    """A link token as markdown: another RFC, a heading in this note, or a web link."""
    if m := re.match(r'(?:\./|https?://www\.rfc-editor\.org/rfc/)?rfc(\d+)(?:\.\w+)?(#.*)?$', href):
        return f'[{text}]({_RFC_HTML.format(int(m.group(1)))}{m.group(2) or ""})'
    if href.startswith('#'):
        target = headings.get(href[1:].replace('\\_', '_')) or refs.get(href[1:].replace('\\_', '_'))
        if target:
            return f'[[#{target}|{text}]]'
        return f'[{text}]({_RFC_HTML.format(number)}{href})'
    return f'[{text}]({urljoin(_RFC_HTML.format(number), href)})'


def _rfc_render(text, number, headings, refs, code=False):
    """Text with link tokens: escaped prose with links, or (code) plain text."""
    out, pos = [], 0
    for m in _LINK.finditer(text):
        out.append(text[pos:m.start()] if code else _rfc_md_escape(text[pos:m.start()]))
        out.append(m.group(2) if code else _rfc_link(m.group(1), _rfc_md_escape(m.group(2)), number, headings, refs))
        pos = m.end()
    out.append(text[pos:] if code else _rfc_md_escape(text[pos:]))
    return ''.join(out)


def grid_table(lines, wrapped=False, escape=None):
    """A +---+ grid table as a markdown table, or None when it isn't one, has one column or has cells
    merged across columns. Two kinds:
    - drawn in text, as in RFCs (wrapped=False): each line is a row, a line with an empty first cell
      continues the row above, and the header is the part above the first inner border, its lines
      joined (else line one); rows drawn a bit off are split on '|'
    - pandoc's grid tables (wrapped=True): the lines between two borders are one row with wrapped
      cells, the header ends at the '+===+' line, which also gives the alignment, and a cell merged
      across rows (a partial border '|    +----+', most columns split) stays in its first row, the rows
      below empty; a border through a few columns only ('+----+    |') joins their lines into one row
    Empty rows are dropped; escape(cell) prepares the text of a cell (RFC prose needs its markdown
    characters escaped)."""
    indent = min(len(l) - len(l.lstrip()) for l in lines)
    lines = [l[indent:].rstrip() for l in lines]
    full = re.compile(r'\+(?:[-=:]+\+)+')
    if not (full.fullmatch(lines[0]) and full.fullmatch(lines[-1])):
        return None
    cols = [i for i, c in enumerate(lines[0]) if c == '+']
    if len(cols) < 3:
        return None            # one column: a box with text laid out inside, not a table
    sections, cells, head_end, align = [], [], None, None   # the lines between borders, as cells
    for l in lines[1:]:
        split = wrapped and not full.fullmatch(l) and '-' in l and re.fullmatch(r'[+|][-=: +|]*', l)
        if split:              # a border through some columns only: the others span both rows
            if [i for i, c in enumerate(l) if c in '+|'] != cols:
                return None
            segments = [l[a + 1:b] for a, b in zip(cols, cols[1:])]
            if sum('-' in g for g in segments) * 2 < len(segments):
                continue       # most columns go on: one row, its split cells joined (a two-line header)
        if full.fullmatch(l) or split:
            if [i for i, c in enumerate(l) if c in '+|'] != cols:
                return None
            sections.append(cells)
            cells = []
            if '=' in l:       # pandoc's header separator: alignment per column
                head_end = len(sections)
                align = [(':' if l[a + 1] == ':' else '') + '---' + (':' if l[b - 1] == ':' else '')
                         for a, b in zip(cols, cols[1:])]
        elif len(l) == cols[-1] + 1 and all(l[i] == '|' for i in cols):
            cells.append([re.sub(r'\s+', ' ', l[a + 1:b]).strip() for a, b in zip(cols, cols[1:])])
        elif not wrapped and l.startswith('|') and l.endswith('|') and l.count('|') == len(cols):
            cells.append([re.sub(r'\s+', ' ', c).strip() for c in l[1:-1].split('|')])   # a row drawn a bit off
        else:
            return None        # a cell spanning columns
    join = lambda a, b: [x + y if re.search(r'\w-$', x) and y else f'{x} {y}'.strip()   # "client-" "formatted"
                         for x, y in zip(a, b)]
    def rows(section):         # the rows of a section, its lines joined as each kind needs
        section = [c for c in section if any(c)]
        if wrapped:
            return [functools.reduce(join, section)] if section else []
        out = []
        for c in section:
            out = out[:-1] + [join(out[-1], c)] if out and not c[0] else out + [c]
        return out
    if head_end is None and not wrapped:
        sections = [sec for sec in sections if any(any(c) for c in sec)]
        head_end = 1 if len(sections) > 1 else None
        if head_end:           # RFC header lines are joined, also when the first cell is empty
            sections[0] = [functools.reduce(join, [c for c in sections[0] if any(c)])]
    head = [r for sec in sections[:head_end or 0] for r in rows(sec)]
    body = [r for sec in sections[head_end or 0:] for r in rows(sec)]
    head = functools.reduce(join, head) if head else (body.pop(0) if body else None)
    if head is None:
        return None
    esc = escape or (lambda c: c)
    row = lambda cells: '| ' + ' | '.join(esc(c).replace('|', '\\|') for c in cells) + ' |'
    return '\n'.join([row(head), '|' + '|'.join(align or ['---'] * len(head)) + '|'] + [row(r) for r in body])


def _rfc_grid_table(lines):
    """A +---+ grid table drawn in an RFC as a markdown table (grid_table), its text escaped."""
    return grid_table(lines, escape=_rfc_md_escape)


def _rfc_front(left, right):
    """An RFC's header: the left column (series, number, category, ISSN) one entry per line, then
    the right one (authors, organisations, date) comma separated."""
    text = '\n'.join(_rfc_md_escape(l) for l in left)
    return text + ('\n\n' + _rfc_md_escape(', '.join(right)) if right else '')


def _rfc_v3_front(page):
    """The header of a newer RFC from its identifiers list, as _rfc_front."""
    dl = re.search(r'<dl id="identifiers">(.*?)</dl>', page, re.S)
    if not dl:
        return ''
    clean = lambda t: re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', t))).strip()
    left, right, published = [], [], ''
    for label, value in re.findall(r'<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>', dl.group(1), re.S):
        label = clean(label).rstrip(':')
        if label == 'Authors':
            right += [clean(t) for t in re.findall(r'<div class="(?:author-name|org)">(.*?)</div>', value, re.S) if clean(t)]
        elif label == 'Published':
            published = clean(value)
        elif label == 'Stream':
            left.append(clean(value))
        else:
            left.append(f'{"Request for Comments" if label == "RFC" else label}: {clean(value)}')
    return _rfc_front(left, right + ([published] if published else []))


def _rfc_text_markdown(page, number):
    """Markdown from an older RFC's HTML (the text version in <pre> blocks)."""
    text = '\n'.join(re.findall(r'<pre[^>]*>(.*?)</pre>', page, re.S))
    text = re.sub(r'<span class="grey">.*?</span>', '\ue030', text, flags=re.S)   # page headers and footers: a page break
    text = re.sub(r'<span id="page-\d+"\s*></span>', '', text).replace('\f', '')
    text = re.sub(r'<span class="h(\d)">(.*?)</span>',                         # headings, with their section id
                  lambda m: '\ue010' + m.group(1) + '\ue011' + (i.group(1) if (i := re.search(r'id="([^"]+)"', m.group(2))) else '')
                  + '\ue011' + re.sub(r'<[^>]+>', '', m.group(2)), text, flags=re.S)
    text = re.sub(r'<a\s[^>]*\bid="(ref-[^"]+)"[^>]*>(.*?)</a>', '\ue020\\1\ue021\\2', text, flags=re.S)
    text = re.sub(r'<a\s[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
                  lambda m: '\ue000' + html.unescape(m.group(1)) + '\ue001' + re.sub(r'<[^>]+>', '', m.group(2)) + '\ue002',
                  text, flags=re.S)
    text = html.unescape(re.sub(r'<[^>]+>', '', text))
    visible = lambda l: re.sub('[\ue000-\ue021]', '', _LINK.sub(lambda m: m.group(2), l))
    # Page footers and headers the HTML doesn't mark: "Paxson, et al.  Standards Track  [Page 11]"
    page_line = re.compile(r'^\S.*\S\s{2,}\[Page \d+\]$|^RFC \d+\s{2,}.*\S\s{2,}\w+ \d{4}$')
    lines = [('\ue030' if page_line.match(visible(l).strip()) else l.rstrip()) for l in text.split('\n')]   # \ue030: page break

    # Pass 1: headings and blocks (consecutive non-blank lines), the section each one is in
    items, headings, refs, block, section = [], {}, {}, [], ''
    in_code = False      # inside program code printed at column 0 (until the next numbered heading)
    page_break = False   # a page break since the last block (code continues there without a blank line)
    def flush():
        nonlocal in_code, page_break
        if block:
            vis = [visible(l) for l in block]
            indent = min(len(v) - len(v.lstrip()) for v in vis)
            code = in_code and (indent != 3 or any(_RFC_CODE.match(v) for v in vis))
            in_code = code
            items.append(('code', section, (list(block), page_break)) if code else ('block', section, list(block)))
            block.clear()
            page_break = False
    started = False
    for i, line in enumerate(lines):
        if line == '\ue030':
            page_break = True
            continue
        if line.strip() == 'Abstract' and not started:
            flush()
            started, section = True, 'Abstract'
            items.append(('heading', 2, 'Abstract'))
            continue
        if m := re.match('^\\s*\ue010(\\d)\ue011([^\ue011]*)\ue011(.*)$', line):
            flush()
            in_code = False
            level, sid, title = int(m.group(1)), m.group(2), re.sub(r'\s+', ' ', m.group(3)).strip()
            if level == 1:                              # the RFC's title: it is the note's title,
                started = True                          # and the header above it ends there
                continue
            section = title
            if sid:
                headings[sid] = title
            items.append(('heading', min(level, 6), title))
            continue
        if not line.strip():
            flush()
            continue
        if started and not line.startswith(' ') and _RFC_CODE_START.match(visible(line)) and not in_code:
            flush()
            in_code = True
        if not block and started and len(line) < 70 and '\ue000' not in line and \
                not (in_code and not _RFC_END_HEADING.fullmatch(line.strip())) and \
                (i + 1 == len(lines) or not lines[i + 1].strip() or lines[i + 1] == '\ue030') and \
                (not line.startswith(' ') or _RFC_END_HEADING.fullmatch(line.strip())):
            section = re.sub(r'\s+', ' ', line).strip()   # unnumbered heading: Abstract, Copyright Notice…
            items.append(('heading', 2, section))
            continue
        if not started:
            items.append(('front', '', line))
            continue
        for rid in re.findall('\ue020([^\ue021]+)\ue021', line):
            refs[rid] = section
        block.append(re.sub('\ue020[^\ue021]+\ue021', '', line))
    flush()
    # A grid table cut by a page break: its pieces (no bottom border, no top border) as one block
    grid = lambda l: re.fullmatch(r'\s*\+(?:[-=]+\+)+\s*', visible(l))
    i = 0
    while i < len(items) - 1:
        prev, cur = items[i], items[i + 1]
        if prev[0] == cur[0] == 'block' and grid(prev[2][0]) and not grid(prev[2][-1]) \
                and all(re.match(r'\s*[|+]', visible(l)) for l in cur[2]):
            items[i:i + 2] = [('block', prev[1], prev[2] + cur[2])]   # more pieces may follow
        else:
            i += 1

    # Pass 2: markdown
    out, front = [], [l for kind, _, l in items if kind == 'front']
    if front:
        while front and not front[-1].strip():
            front.pop()
        left, right = [], []                          # the header's two columns: series, number, category…
        for l in front:                               # and authors, organisations, date
            if m := re.fullmatch(r'(\S.*?)?(?:\s{2,}(\S.*))?', visible(l).strip('\n').rstrip()):
                left += [m.group(1)] if m.group(1) else []
                right += [m.group(2)] if m.group(2) else []
        out.append(_rfc_front(left, right))
    last = ''                    # kind of the last output: 'para' and 'item' can continue after a page break
    for kind, section, data in items:
        if kind == 'heading':    # ('heading', level, title)
            if data.lower() == 'table of contents':
                continue         # the note's own Contents links every section
            out.append('#' * section + ' ' + _rfc_md_escape(data))
            last = 'heading'
            continue
        if kind == 'code':
            code_lines, after_break = data
            body = '\n'.join(_rfc_render(l, number, headings, refs, code=True) for l in code_lines)
            if last == 'code':          # code split by blank lines or a page break: one block
                out[-1] = out[-1][:-4] + ('\n' if after_break else '\n\n') + body + '\n```'
            else:
                out.append('```c\n' + body + '\n```')
            last = 'code'
            continue
        if kind != 'block':
            continue
        vis = [visible(l) for l in data]
        indent = min(len(l) - len(l.lstrip()) for l in vis)
        if 'table of contents' in section.lower():
            continue
        if 'address' in section.lower():   # Authors' Addresses: one line per line
            out.append('\n'.join(_rfc_render(l.strip(), number, headings, refs) for l in data))
            last = 'address'
            continue
        art = any(re.search(r'\S {3,}\S|[|+]-{2,}|-{4,}|\|\s', v.strip()) for v in vis)
        short = max(len(v) for v in vis) < 60 and len(vis) > 1
        marker = _RFC_LIST.match(vis[0].lstrip())
        # Formulas: indented lines of assignments and operators that don't end like a sentence
        formula = indent > 3 and not marker and all(
            re.search(r'<-|[=+*/^]|\w\s?\(', v) and not re.search(r'[.!?]["\')]?$', v.strip()) for v in vis)
        if art and (table := _rfc_grid_table(vis)):
            out.append(table)
            last = 'table'
            continue
        abnf = indent > 3 and any(v.lstrip().startswith(';') for v in vis)   # ABNF comments: prose never starts with ;
        if art or formula or abnf or (indent >= 6 and short and not marker):
            body = '\n'.join(_rfc_render(l[min(indent, 3):], number, headings, refs, code=True) for l in data)
            grammar = abnf or any(re.match(r'\s*[A-Za-z][\w-]*\s+=/?\s', v) for v in vis)   # ABNF rules
            if grammar and last == 'grammar':   # a grammar split by blank lines: one block
                out[-1] = out[-1][:-4] + '\n\n' + body + '\n```'
            else:
                out.append('```text\n' + body + '\n```')
            last = 'grammar' if grammar else 'code'
            continue
        joined = re.sub(r'\s+', ' ', ' '.join(l.strip() for l in data))
        depth = max(0, (indent - 3) // 3)
        if last in ('para', 'item') and not marker and re.match(r'[a-z]', joined) \
                and not re.search(r'[.:;!?)"\]]$', out[-1]):   # a sentence cut by a page break
            out[-1] += ' ' + _rfc_render(joined, number, headings, refs)
            continue
        last = 'item' if marker else 'para'
        if marker:   # bullets lose their marker; numbered or labelled items keep their label
            mark = marker.group(1)
            label = '' if mark in ('o', '*', '-', '+') else _rfc_md_escape(mark) + ' '
            out.append('  ' * depth + '- ' + label + _rfc_render(joined[len(mark):].lstrip(), number, headings, refs))
        else:
            out.append(_rfc_render(joined, number, headings, refs))
    return '\n\n'.join(o for o in out if o)


def _rfc_v3_markdown(page, number):
    """Markdown from a newer RFC's HTML (xml2rfc v3), parsed by defuddle after clean-up."""
    page = re.sub(r'<a[^>]*class="[^"]*(?:pilcrow|toplink)[^"]*"[^>]*>.*?</a>', '', page, flags=re.S)   # ¶ and ▲
    page = re.sub(r'<a[^>]*class="[^"]*selfRef[^"]*"[^>]*>(.*?)</a>', r'\1', page, flags=re.S)
    # People's names, dates and the authors' addresses, which defuddle drops as bylines: names and
    # dates as plain text, the addresses section taken out here and added after the body, one line per entry
    page = re.sub(r'<span class="contact-name">(.*?)</span>', lambda m: re.sub(r'\s+', ' ', m.group(1)), page, flags=re.S)
    page = re.sub(r'<time\b[^>]*>(.*?)</time>', r'\1', page, flags=re.S)   # a reference's date, at the end of the page
    clean = lambda t: re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', t))).strip()
    authors = ''
    if m := re.search(r'<section id="[^"]+">\s*<h2 id="name-authors?-address(?:es)?">(.*?)</h2>(.*?)</section>', page, re.S):
        cards = ['\n'.join(_rfc_md_escape(t) for d in re.findall(r'<div\b[^>]*>(.*?)</div>', card, re.S) if (t := clean(d)))
                 for card in re.findall(r'<address\b[^>]*>(.*?)</address>', m.group(2), re.S)]
        authors = f'## {_rfc_md_escape(clean(m.group(1)))}\n\n' + '\n\n'.join(c for c in cards if c)
        page = page[:m.start()] + page[m.end():]
    # Section and reference targets: heading text by id
    headings, refs = {}, {}
    for sec in re.finditer(r'<section id="([^"]+)">\s*<h(\d)[^>]*>(.*?)</h\2>', page, re.S):
        title = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', sec.group(3)))).strip()
        headings[sec.group(1)] = title
        if m := re.search(r'id="(name-[^"]+)"', sec.group(0)):
            headings[m.group(1)] = title
    for m in re.finditer(r'<div id="([^"]+)">\s*<section id="([^"]+)">', page):   # a named anchor around a section
        if m.group(2) in headings:
            headings.setdefault(m.group(1), headings[m.group(2)])
    for dl in re.finditer(r'<dl class="references">(.*?)</dl>', page, re.S):
        heads = list(re.finditer(r'<h(\d)[^>]*>(.*?)</h\1>', page[max(0, dl.start() - 3000):dl.start()], re.S))
        if not heads:
            continue
        title = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', heads[-1].group(2)))).strip()
        for rid in re.findall(r'<dt id="([^"]+)"', dl.group(1)):
            refs[rid] = title
    # Any other target (a table, figure or paragraph): the section it is in
    starts = [(sec.start(), headings[sec.group(1)]) for sec in re.finditer(r'<section id="([^"]+)">', page)
              if sec.group(1) in headings]
    for tid in re.finditer(r'\bid="([^"]+)"', page):
        if tid.group(1) not in headings and tid.group(1) not in refs and \
                (i := bisect.bisect(starts, (tid.start(), '\uffff'))):
            headings[tid.group(1)] = starts[i - 1][1]
    page = re.sub(r'<a\s[^>]*href="(#[^"]*)"[^>]*>(.*?)</a>',
                  lambda m: '\ue000' + m.group(1) + '\ue001' + html.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip() + '\ue002',
                  page, flags=re.S)
    # defuddle's clutter filter drops a whole section whose id ("client-share", "shared-secret"),
    # heading ("New Cookie for NTPv4", "Terms and Abbreviations") or text reads like a share
    # button, cookie banner or terms, or that holds an <aside>: ids are dropped (the links are
    # resolved above), headings go in as tokens and come back afterwards, sections are marked as
    # content (its scorer skips those), asides become quotes
    front = _rfc_v3_front(page)                   # the header, the running page header and the title
    page = re.sub(r'<table class="ears">.*?</table>|<dl id="identifiers">.*?</dl>|<h1 id="(?:rfcnum|title)">.*?</h1>',
                  '', page, flags=re.S)
    page = re.sub(r'(<[a-z][a-z0-9]*)\s+id="[^"]*"', r'\1', page)
    heads = []
    def hide(m):                                  # m: opening tag, tag name, inner HTML
        text = re.sub(r'<[^>]+>', '', _LINK.sub(lambda l: l.group(2), m.group(3)))
        heads.append(_rfc_md_escape(text := re.sub(r'\s+', ' ', html.unescape(text)).strip()))
        num = re.match(r'(?:Appendix )?(?:\d+|[A-Z])(?:\.\d+)*\. |', text).group(0)   # keeps the section
        return f'{m.group(1)}\ue003{num}RFC section heading {len(heads) - 1}\ue004</{m.group(2)}>'
    page = re.sub(r'(<(h[1-6])\b[^>]*>)(.*?)</\2>', hide, page, flags=re.S)
    page = page.replace('<section>', '<section class="content">')
    page = re.sub(r'<(/?)aside\b', r'<\1blockquote', page)
    d = fetch_defuddle(_RFC_HTML.format(number), page=page)
    md = d.get('content') or ''
    md = _LINK.sub(lambda m: _rfc_link(m.group(1), m.group(2), number, headings, refs), md)
    md = re.sub('\ue003[^\ue004]*?RFC section heading (\\d+)\ue004', lambda m: heads[int(m.group(1))], md)
    return (front + '\n\n' if front else '') + md.strip() + ('\n\n' + authors if authors else '')


def rfc_markdown(number):
    """An RFC as markdown with its links (headings, paragraphs, lists, figures as text blocks,
    links to other RFCs, sections and references), or None when the HTML can't be converted."""
    page, _ = fetch_page(_RFC_HTML.format(number), max_time=30)
    try:
        if re.search(r'<section id="section-1"', page):
            md = _rfc_v3_markdown(page, number)
        elif '<pre' in page:
            md = _rfc_text_markdown(page, number)
        else:
            return None
    except Exception:
        return None
    return md if len(md.split()) >= 300 else None


# Crossref types whose landing page, when it's not free, shows an abstract (often with the reference
# list) rather than the work itself: there only explicit full-text links count, not the page
_ARTICLE_TYPES = {'journal-article', 'proceedings-article', 'book-chapter', 'book', 'monograph',
                  'edited-book', 'reference-entry', 'posted-content'}


def fulltext_from_page(page_url, allow_self=True):
    """Full text of a document that is published as a web page instead of a PDF (RFCs, reports,
    open-access HTML articles): the page's citation_fulltext_html_url tag or a same-site link
    labelled HTML / Full text / Plain text, else (allow_self) the page itself, parsed like a web
    page. Only a result of FULLTEXT_MIN_WORDS words or more counts (an abstract page stays below)."""
    page, page_url = fetch_page(page_url, max_time=20)   # after redirects (doi.org -> publisher), for relative links
    links = re.findall(r'<meta[^>]+name=["\']citation_fulltext_html_url["\'][^>]+content=["\']([^"\']+)', page, re.I)
    links += [href for href, label in re.findall(r'<a\b[^>]*href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', page, re.I | re.S)
              if _FULLTEXT_LINK.match(re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', html.unescape(label))).strip())]
    site = lambda u: '.'.join(urlparse(u).netloc.split('.')[-2:])
    links = [u for u in dict.fromkeys(urljoin(page_url, html.unescape(l)) for l in links) if site(u) == site(page_url)]
    # HTML first (it keeps the links), plain text next, the free page itself last
    for link in sorted(links, key=lambda u: u.lower().endswith('.txt')) + ([page_url] if allow_self else []):
        d = parse_page(page, page_url) if link == page_url else parse_page(*fetch_page(link))
        if usable(d) and d.get('wordCount', 0) >= FULLTEXT_MIN_WORDS:
            return dict(d, content=plain_text_document(d.get('content') or ''), url=link,
                        source=link if link != page_url else '')
    return None


def plain_text_document(content):
    """A page that is essentially preformatted text (an RFC, a .txt document) as one text block:
    its code blocks (often one per printed page) are joined and the page chrome around them is
    dropped. Other pages are returned unchanged."""
    blocks = re.findall(r'^```[^\n]*\n(.*?)\n```[ \t]*$', content, re.S | re.M)
    if blocks and sum(len(b.split()) for b in blocks) >= 0.8 * len(content.split()):
        return '```text\n' + '\n'.join(b.rstrip() for b in blocks) + '\n```'
    return content


def build_paper(url, project, created, pdf_file=None, converted=None):
    """Fetch an academic paper and build an Obsidian note.
    pdf_file: a PDF of this paper already at hand (e.g. a local file whose first page
    named the DOI); used instead of downloading one.
    converted: (markdown, images, method) of pdf_file, when it was already converted."""
    doi      = extract_doi(url)
    arxiv_id = extract_arxiv_id_from_url(url)
    if doi and not arxiv_id:
        arxiv_id = extract_arxiv_id_from_doi(doi)

    # arxiv.org/abs links have no DOI: their LaTeX \author block can hold e-mails and affiliations
    meta = get_paper_metadata(doi) if doi else _get_paper_metadata_arxiv(arxiv_id) if arxiv_id else {}

    if not arxiv_id and doi and not converted:   # a converted PDF needs no preprint
        print('Checking for arXiv preprint...', file=sys.stderr)
        arxiv_id = find_arxiv_id(doi)
    if converted:
        arxiv_id = None
        if arxiv_id:
            print(f'Found arXiv preprint: {arxiv_id}', file=sys.stderr)

    content     = ''
    images_dict = {}
    method      = ''
    bbl_key_map = {}
    pdf_path    = None
    # RFCs: the RFC Editor's HTML as markdown with its links (falls back to the text version below)
    rfc = re.fullmatch(r'10\.17487/rfc(\d+)', doi or '', re.IGNORECASE)
    if rfc and not converted:
        print(f'Converting RFC {int(rfc.group(1))} from the RFC Editor HTML...', file=sys.stderr)
        if md := rfc_markdown(int(rfc.group(1))):
            content, method, meta['web_text'] = md, 'web', True
            meta['fulltext_url'] = _RFC_HTML.format(int(rfc.group(1)))
            arxiv_id = None
    with tempfile.TemporaryDirectory() as tmp_dir:
        if arxiv_id:
            if not shutil.which('pandoc'):
                print('pandoc not found — install with: brew install pandoc', file=sys.stderr)
                print('Falling back to PDF path...', file=sys.stderr)
                arxiv_id = None
            else:
                print(f'Downloading arXiv LaTeX source ({arxiv_id})...', file=sys.stderr)
                tex_path = get_arxiv_latex(arxiv_id, tmp_dir)
                if tex_path:
                    latex_meta = _metadata_from_latex(tex_path)
                    if _fuller_names(meta.get('authors') or [], latex_meta.get('authors') or []):
                        meta['authors'] = latex_meta['authors']   # 'Rama Cont' instead of Crossref's 'R. Cont'
                    for k, v in latex_meta.items():
                        if v and not meta.get(k):
                            meta[k] = v
                    if doi:
                        meta['doi'] = doi
                    print('Converting LaTeX → Markdown via pandoc...', file=sys.stderr)
                    arxiv_pdf = []
                    def _arxiv_pdf():
                        # the paper's PDF, for figures drawn in LaTeX: downloaded once, when needed
                        if not arxiv_pdf:
                            path = os.path.join(tmp_dir, 'arxiv.pdf')
                            ctype, _ = fetch_pdf(f'https://arxiv.org/pdf/{arxiv_id}', path, 60)
                            arxiv_pdf.append(path if 'pdf' in ctype.lower() and os.path.isfile(path)
                                             and os.path.getsize(path) > 1000 else None)
                        return arxiv_pdf[0]
                    content = latex_to_markdown(tex_path, tmp_dir, _arxiv_pdf)
                    if content:
                        content = fix_paper_markdown(content, latex=True)
                        method  = 'arxiv'
                        meta['pdf_url'] = f'https://arxiv.org/pdf/{arxiv_id}'
                        # Collect figure files from the source dir (and its subfolders, e.g. figures/)
                        # before tmp_dir is cleaned up, keyed by their path relative to it. PDF/EPS
                        # figures are rendered to PNG/JPG by download_images → finalize_image.
                        _IMG_EXT = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.pdf', '.eps', '.ps'}
                        src_dir = os.path.dirname(tex_path)
                        for _root, _dirs, _files in os.walk(src_dir):
                            for _fname in _files:
                                if os.path.splitext(_fname)[1].lower() in _IMG_EXT:
                                    _full = os.path.join(_root, _fname)
                                    _rel = os.path.relpath(_full, src_dir).replace(os.sep, '/')
                                    try:
                                        with open(_full, 'rb') as _f:
                                            images_dict[_rel] = base64.b64encode(_f.read()).decode()
                                    except Exception:
                                        pass
                        # Build citation key → number map from .bbl if present
                        bbl_key_map = {}
                        for _fname in os.listdir(src_dir):
                            if _fname.endswith('.bbl'):
                                try:
                                    with open(os.path.join(src_dir, _fname), encoding='utf-8', errors='replace') as _f:
                                        _bbl = _f.read()
                                    _keys = re.findall(r'\\bibitem(?:\[[^\]]*\])?\{([^}]+)\}', _bbl)
                                    bbl_key_map = {k: i + 1 for i, k in enumerate(_keys)}
                                except Exception:
                                    pass
                                break

        if not content:
            pdf_path = pdf_file
            if not pdf_path and arxiv_id:
                print(f'Trying arXiv PDF ({arxiv_id})...', file=sys.stderr)
                arxiv_pdf_url = f'https://arxiv.org/pdf/{arxiv_id}'
                arxiv_pdf_path = os.path.join(tmp_dir, 'arxiv.pdf')
                ctype, server_name = fetch_pdf(arxiv_pdf_url, arxiv_pdf_path, 30)
                if 'pdf' in ctype.lower() and \
                        os.path.exists(arxiv_pdf_path) and os.path.getsize(arxiv_pdf_path) > 1000:
                    pdf_path = arxiv_pdf_path
                    _set_pdf_name(server_name or f'{arxiv_id}.pdf')
            if not pdf_path and doi:
                print('Trying direct PDF download...', file=sys.stderr)
                pdf_path = fetch_doi_pdf(doi, tmp_dir)
            if not pdf_path and doi:
                # A free copy (OpenAlex) before the shadow: a direct PDF link, else the
                # free page in the browser (publishers like ams.org block scripts)
                free_pdfs, free_page = openalex_free(doi)
                for link in free_pdfs:
                    print(f'Trying a free copy{_known_site(link)}...', file=sys.stderr)
                    pdf_path = _download_pdf(link, tmp_dir)
                    if pdf_path:
                        break
                # No PDF: the text may be published as a web page (RFCs, reports, open-access HTML).
                # Checked on the free page and the DOI's own landing page before any browser step;
                # a journal article's landing page only counts through an explicit full-text link.
                landing = f'https://doi.org/{doi}'
                pages = [(free_page, True)] if free_page else []
                if not free_page or free_page.lower().rstrip('/') != landing.lower():
                    pages.append((landing, meta.get('type') not in _ARTICLE_TYPES))
                for page, allow_self in pages if not pdf_path else []:
                    print(f'Looking for the full text as a web page{_known_site(page)}...', file=sys.stderr)
                    web = fulltext_from_page(page, allow_self)
                    if web:
                        print(f'Full text found as a web page: {web["url"]}', file=sys.stderr)
                        content, method, meta['fulltext_url'] = web['content'], 'web', web['source']
                        meta['web_text'] = True
                        break
                if not pdf_path and free_page and not content:
                    pdf_path = wait_for_shadow_pdf(doi, meta.get('title', ''), url=free_page, label='the free version')
            if not pdf_path and doi and not content:
                if SHADOW_BASE_URL:
                    pdf_path = wait_for_shadow_pdf(doi, meta.get('title', ''))
                else:
                    print('Paper is not publicly accessible and no shadow is configured (set SHADOW_BASE_URL).', file=sys.stderr)
            if not pdf_path and not content:
                print('Could not retrieve PDF.', file=sys.stderr)
                return '', {}, {}
        _processing_slot()   # the paper is here, now wait for a turn to convert it
        if not content and pdf_path:
            content, images_dict, method = converted or pdf_to_markdown(pdf_path)
            with open(pdf_path, 'rb') as f:
                meta['pdf'] = f.read()   # for --keep-pdf; tmp_dir is gone once this returns
            if content:
                content = fix_paper_markdown(content)

    if not content:
        print('Failed to extract paper content.', file=sys.stderr)
        sys.exit(1)

    # Strip leading blank lines and empty blockquotes.
    # For the LaTeX/arXiv path the title lives in pandoc's YAML frontmatter (already
    # stripped); the first H1 is the real first section — do NOT remove it.
    # For the PDF/Datalab path the title appears as a duplicate H1 — strip it.
    lines = content.split('\n')
    while lines and (not lines[0].strip() or re.match(r'^>\s*$', lines[0])):
        lines.pop(0)
    if method != 'arxiv' and lines and re.match(r'^#\s+', lines[0]):
        lines.pop(0)
    while lines and not lines[0].strip():
        lines.pop(0)
    content = '\n'.join(lines).strip()

    # If the LaTeX source provided an abstract (Elsevier frontmatter etc.), prepend it
    abstract_text = meta.get('abstract', '')
    if abstract_text and not re.search(r'#{1,4}\s+\*{0,3}Abstract\*{0,3}\b', content, re.IGNORECASE):
        content = f'## Abstract\n\n{abstract_text}\n\n' + content
    # Normalise abstract heading: "--- Abstract" → "Abstract"
    content = re.sub(r'^(#{1,4})\s*---\s*Abstract', r'\1 Abstract', content,
                     flags=re.MULTILINE | re.IGNORECASE)

    # Fix paper structure: strip pre-title content, remove duplicate titles, move abstract to top
    if method != 'web':   # the PDF repairs (text before the title, duplicate titles…) don't apply to a web page
        fixed = _fix_paper_structure(content, meta.get('title', ''), meta.get('authors', []), ai_paragraphs=method == 'datalab')
        if len(fixed.split()) < 0.7 * len(content.split()):   # a clean-up never removes most of a paper
            print(f'WARNING: the structure clean-up would drop {len(content.split()) - len(fixed.split())} of '
                  f'{len(content.split())} words — kept the text as converted.', file=sys.stderr)
        else:
            content = fixed
    # Extract keywords from content (removed from body, added as tags below)
    content, paper_keywords = _extract_paper_keywords(content)

    # Extract abstract text for Gemini context
    abstract_m = re.search(
        r'#{1,4}\s+Abstract\s*\n+(.*?)(?=\n#{1,4}\s|\Z)', content,
        re.DOTALL | re.IGNORECASE
    )
    gemini_context = abstract_m.group(1).strip() if abstract_m else ''
    if len(gemini_context.split()) < MIN_WORDS:   # no abstract, or an empty one: the start of the text
        gemini_context = ' '.join(content.split()[:800])

    title   = clean_heading_text(meta.get('title', ''))
    authors = meta.get('authors', [])
    ai_desc, _, ai_tags, _ = ai_enrich(title, ', '.join(authors[:3]), gemini_context)

    # Replace citation keys with numbers from .bbl (e.g. [GWW] → [4], [Wu11 Thm 1] → [16, Thm 1],
    # [anthony1998mean, larsen2007diffusion] → [3, 24]: every key of a list, not just the first)
    if bbl_key_map:
        _keys_pat = '|'.join(re.escape(k) for k in sorted(bbl_key_map, key=len, reverse=True))
        def _replace_cite(m):
            key, rest = m.group(1), m.group(2) or ''
            num = bbl_key_map.get(key)
            rest = re.sub(r'(,\s*)(' + _keys_pat + r')(?=\s*(?:,|$))',
                          lambda r: f'{r.group(1)}{bbl_key_map[r.group(2)]}', rest)
            return f'[{num}{rest}]' if num else m.group(0)
        content = re.sub(r'\[(' + _keys_pat + r')([\s,][^\]]+)?\]', _replace_cite, content)

    # Build TOC from headings after abstract only, insert before first post-abstract section
    content = link_safe_headings(drop_printed_contents(content))
    abstract_end_m = re.search(r'#{1,4}\s+\*{0,3}Abstract\*{0,3}[^\n]*\n', content, re.IGNORECASE)
    toc_source = content[abstract_end_m.end():] if abstract_end_m else content
    toc = build_index(toc_source, min_level=1)
    if toc:
        next_sec = re.search(r'\n(#{1,4}\s+(?!\*{0,3}Abstract\b))', content, re.IGNORECASE)
        if next_sec:
            ins = next_sec.start(1)
            content = content[:ins] + _toc_section(toc) + '\n\n' + content[ins:]

    published = meta.get('published', '')
    journal   = meta.get('journal', '')
    doi_str   = meta.get('doi', doi or '')
    words     = len(re.findall(r'\S+', content))

    kw_tags = []
    for kw in paper_keywords:
        kw_slug = _slug(kw)
        if kw_slug:
            kw_tags.append(kw_slug)

    author_lines = (['author:'] + [f'  - {yaml_str(a)}' for a in authors]) if authors else []
    fm = build_frontmatter(created, list(ai_tags) + kw_tags, [
        frontmatter_field('title', title),
        f'description: {yaml_str(ai_desc or "[Description to be added]")}',
        frontmatter_url(url, meta.get('fulltext_url')),   # the web page the text came from, if not a PDF
        None if meta.get('web_text') else frontmatter_field('filename', PDF_ORIGINAL_NAME),   # the PDF's own file name
        f'doi: {doi_str}' if doi_str else None,
        frontmatter_field('issn', paper_issn(doi_str, meta, content) if doi_str else ''),
        frontmatter_field('isbn', paper_isbn(meta, content)),
        *author_lines,
        frontmatter_field('published', published),
        frontmatter_field('publication', journal),
        f'words: {words}',
        method_field(method),
    ])

    heading = f'# {md_title(title)}' if title else ''
    parts   = [fm] + ([heading] if heading else []) + [content]
    return '\n\n'.join(parts), images_dict, meta


def title_from_content(content):
    """Extract title from first # or ## heading, or return empty string."""
    for prefix in (r'^# ', r'^## '):
        m = re.search(prefix + r'(.+)$', content, re.MULTILINE)
        if m:
            return m.group(1).strip()
    return ''


def build_article(d, url, project, created, method=None):
    title     = clean_heading_text(strip_title_suffix(d.get('title', '') or title_from_content(d.get('content', ''))))
    author    = d.get('author', '')
    published = (d.get('published') or '')[:10]
    site      = d.get('site', '')
    words     = d.get('wordCount')
    content   = d.get('content', '')
    # Strip leading heading from content if it duplicates the title (or its first component)
    if title:
        first_component = re.split(r'\s+[-—|]\s+', title)[0].strip()
        candidates = [title] + ([first_component] if first_component != title else [])
        for candidate in candidates:
            new_content = re.sub(r'^\s*#{1,2}\s+' + re.escape(candidate) + r'\s*\n?', '', content).lstrip()
            if new_content != content:
                content = new_content
                break

    # Gemini enrichment
    ai_desc, ai_summary, ai_tags, _ = ai_enrich(title, author, content)

    # Build index from article headings
    content = link_safe_headings(content)
    index = build_index(content)

    fm_description = ai_desc if ai_desc else '[Description to be added]'
    fm = build_frontmatter(created, ai_tags, [
        frontmatter_field('title', title),
        f'description: {yaml_str(fm_description)}',
        frontmatter_url(url, d.get('archive_url')),   # archived copy as a second source
        *([f'author:\n  - {yaml_str(author)}'] if author else []),
        frontmatter_field('published', published),
        frontmatter_field('updated', d.get('updated')),   # e.g. a CMS's updatedAt (archived content API)
        frontmatter_field('site', site),
        frontmatter_field('words', words, quote=False) if words else None,
        method_field(method),
    ])
    summary = ai_summary if ai_summary else '[Summary to be added]'

    index_section = ('\n' + _toc_section(index, 'Index') + '\n') if index else '\n---\n'

    return f"""{fm}

---

# {md_title(title)}

## Summary

{summary}
{index_section}
{content}
"""


def build_pdf(url, project, created, skip_doi=False):
    """Download (or copy) a plain PDF and build an Obsidian note."""
    skip_doi = skip_doi or bool(PAGE_RANGE) or AS_TYPE == 'doc'   # an excerpt, or --as doc: no paper lookup
    local_path = url if os.path.isabs(url) else None
    with tempfile.TemporaryDirectory() as tmp_dir:
        pdf_name = os.path.basename(url if local_path else urlparse(url).path) or 'document.pdf'
        if not pdf_name.lower().endswith('.pdf'):
            pdf_name += '.pdf'
        pdf_path = os.path.join(tmp_dir, pdf_name)
        if local_path:
            import shutil as _shutil
            _shutil.copy2(local_path, pdf_path)
            _set_pdf_name(local_path)
        else:
            print('Downloading PDF...', file=sys.stderr)
            _set_pdf_name(fetch_pdf(url, pdf_path, 115, archives=True, load=True)[1])
        if not os.path.exists(pdf_path) or os.path.getsize(pdf_path) < 1024:
            print(f'Failed to download PDF or file too small.\n{refused_message(url)}', end='', file=sys.stderr)
            open_for_user(url)
            return '', {}, {}

        # Scan first ~64KB of raw bytes for embedded ASCII text, then check for DOI
        with open(pdf_path, 'rb') as _f:
            raw = _f.read(65536)
        first_page = b' '.join(re.findall(rb'[\x20-\x7e]{4,}', raw)).decode('ascii', errors='ignore')
        doi = extract_doi_from_pdf_text(first_page)
        pdf_title = _pdf_meta_title(pdf_path)
        first_line = _pdf_first_line_title(pdf_path)
        if not doi and not skip_doi:
            # Text layer of the first pages (raw bytes are usually compressed), then Crossref
            text = _pdf_first_pages_text(pdf_path)
            doi = extract_doi_from_pdf_text(text)
            if doi and not _title_on_pages((get_paper_metadata(doi) or {}).get('title', ''), text):
                doi = None   # a cited paper's DOI, not this one's
            if not doi:
                doi = crossref_doi_for_pdf(text, _pdf_meta_title(pdf_path, raw=True), os.path.basename(url))
                if doi:
                    print(f'Found in Crossref by title: {doi}', file=sys.stderr)
        if doi and not skip_doi:
            print(f'DOI found: {doi} — processing as paper...', file=sys.stderr)
            with open(pdf_path, 'rb') as f:
                return None, None, {'redirect_doi': doi, 'pdf_bytes': f.read()}

        content, images_dict, method = pdf_to_markdown(pdf_path)
        with open(pdf_path, 'rb') as f:
            pdf_bytes = f.read()             # for --keep-pdf and book detection; tmp_dir goes with this block
        pdf_authors, pdf_published = _pdf_meta_people_date(pdf_path, content or '')
        if content and not doi and not skip_doi:
            # Scans without a text layer only become readable now: search Crossref with the converted text
            head = re.search(r'^#{1,2}\s+(.+)$', content, re.M)
            doi = crossref_doi_for_pdf(content[:4000], head.group(1).strip() if head else '', os.path.basename(url))
            if doi:
                print(f'Found in Crossref from the converted text: {doi} — saving as paper...', file=sys.stderr)
                with open(pdf_path, 'rb') as f:
                    return None, None, {'redirect_doi': doi, 'pdf_bytes': f.read(),
                                        'converted': (content, images_dict, method)}

    if not content or len(content.split()) < MIN_WORDS:
        print('PDF conversion produced no usable content.', file=sys.stderr)
        return '', {}, {}

    # Title from the first heading when it opens the document (at most a running header before it; with
    # --pages it is whatever heading comes first, so not the title), else the PDF's title or file name
    title_match = re.search(r'^#{1,2}\s+(.+)$', content, re.MULTILINE)
    if title_match and (PAGE_RANGE or len(content[:title_match.start()].split()) > 30):
        title_match = None
    if title_match:
        title = title_match.group(1).strip()
        content = content[title_match.end():].lstrip('\n')
        # A cover title set over several lines in different sizes becomes several headings
        # ('Web API Specification for the' / 'OTC Reporting Facility' / 'File Downloads - ORF'):
        # the next heading belongs to it while it ends in a word no title ends with, and so does one
        # right after that continuation in the same size
        level = None
        while True:
            nxt = re.match(r'(#{1,6})\s+(.+)\n*', content)
            dangling = re.search(r'\b(?:the|a|an|of|for|and|or|to|in|on|with|from|by|at)$|[-–&:,]$', title, re.I)
            if not nxt or not (dangling or nxt.group(1) == level):
                break
            level = nxt.group(1)
            title = f'{title} {nxt.group(2).strip()}'
            content = content[nxt.end():]
    else:
        # The first line of the text layer when the conversion dropped it (marker took it for a page header)
        dropped = first_line and _slug(first_line) not in _slug(' '.join(content.split()[:60]))
        title = pdf_title or (first_line if dropped else '') or re.sub(r'[-_]+', ' ', os.path.splitext(pdf_name)[0]).strip()
    title = clean_heading_text(title)

    words = len(content.split())
    ai_desc, ai_summary, ai_tags, _ = ai_enrich(title, '', content)

    link = PDF_SOURCE if local_path else url   # where the PDF came from (--source), when known
    if not link:
        site = ''
    else:
        p = urlparse(link)
        root_url = f'{p.scheme}://{p.netloc}'
        site = fetch_defuddle(root_url).get('site', '')
        if not site:
            parts = p.netloc.split('.')
            if len(parts) > 2:
                site = fetch_defuddle(f'{p.scheme}://www.{".".join(parts[-2:])}').get('site', '')

    fm = build_frontmatter(created, ai_tags, [
        frontmatter_field('title', title),
        f'description: {yaml_str(ai_desc or "[Description to be added]")}',
        *([frontmatter_url(link)] if link else []),
        frontmatter_field('filename', PDF_ORIGINAL_NAME),   # the PDF's own file name
        frontmatter_field('isbn', paper_isbn({}, content)),          # printed in the document
        frontmatter_field('issn', paper_issn('', {}, content)),
        *(['author:'] + [f'  - {yaml_str(a)}' for a in pdf_authors] if pdf_authors else []),
        frontmatter_field('published', pdf_published),
        frontmatter_field('site', site),
        frontmatter_field('words', words, quote=False),
        method_field(method),
    ])
    summary = ai_summary or '[Summary to be added]'
    content = link_safe_headings(content)
    index = build_index(content)
    index_section = ('\n' + _toc_section(index, 'Index') + '\n') if index else '\n---\n'

    note = f"""{fm}

---

# {md_title(title)}

## Summary

{summary}
{index_section}
{content}
"""
    return note, images_dict, {'title': title, 'pdf': pdf_bytes}


def get_vault_path():
    """Return vault path: VAULT_PATH setting, else ~/Documents/Obsidian."""
    return os.path.expanduser(VAULT_PATH or '~/Documents/Obsidian')


def project_category(project):
    """The category of an existing project folder: the one top-level vault folder that has a folder
    named project in it, or '' (none, or more than one)."""
    vault = get_vault_path()
    try:
        found = [c for c in os.listdir(vault)
                 if not c.startswith('.') and os.path.isdir(os.path.join(vault, c, project))]
    except OSError:
        return ''
    return found[0] if len(found) == 1 else ''


def get_save_dir(vault, category, project, subdir):
    """Build save directory path. category and project are optional; SAVE_SUBFOLDER, when set,
    replaces the per-type subdir (docs, papers, transcripts)."""
    parts = [vault] + ([category] if category else []) + ([project] if project else []) + [SAVE_SUBFOLDER or subdir]
    return os.path.join(*parts)


def format_saved_path(category, project, subdir, filename):
    """Format the 'Saved to ...' confirmation string."""
    parts = ([category] if category else []) + ([project] if project else []) + [SAVE_SUBFOLDER or subdir, filename]
    return '/'.join(parts)


_TRANSLIT = str.maketrans({'ß': 'ss', 'æ': 'ae', 'œ': 'oe', 'ø': 'o', 'ł': 'l', 'đ': 'd',
                            'ð': 'd', 'þ': 'th', 'ı': 'i'})
_APOSTROPHES = re.compile("['\u2018\u2019\u02bc\u0060\u00b4]")


_ABBREVIATION = re.compile(r'(?<![\w.])(?:[^\W\d_]{1,2}\.){2,}')   # U.S., Ph.D., e.g.


_GREEK = '\u0370-\u03ff\u1f00-\u1fff\u00b5'
_LONE_GREEK = re.compile(f'(?<![{_GREEK}])[{_GREEK}](?![{_GREEK}])')


def _greek_name(c):
    """The name of a Greek letter: φ, ϕ -> phi, Δ -> delta, ς -> sigma, µ -> mu ('' if not a letter)."""
    words = re.sub(r' WITH .*', '', unicodedata.name(unicodedata.normalize('NFKC', c), '')).split()
    words = [w for w in words if w not in ('GREEK', 'SMALL', 'CAPITAL', 'LETTER', 'SYMBOL', 'FINAL')]
    return words[0].lower() if unicodedata.category(c).startswith('L') and words else ''


def _slug(text):
    """Kebab-case slug. Latin letters become plain ASCII (Guéant -> gueant, ß -> ss); other scripts
    (Greek, Cyrillic, kanji…) are kept as they are, but lone Greek letters in a text without Greek
    words are written out (the φ accrual -> the-phi-accrual). Apostrophes and abbreviation dots join words instead of
    splitting them (O'Hara -> ohara, U.S. -> us); & becomes 'and'."""
    text = _APOSTROPHES.sub('', text)
    text = _ABBREVIATION.sub(lambda m: m.group(0).replace('.', ''), text)
    text = unicodedata.normalize('NFC', text.replace('&', ' and ').lower().translate(_TRANSLIT))
    if not re.search(f'[{_GREEK}]{{2}}', text):           # no Greek words: lone letters are symbols
        text = _LONE_GREEK.sub(lambda m: f' {_greek_name(m.group(0)) or m.group(0)} ', text)
    out = []
    for c in text:
        if c.isascii():
            out.append(c if c.isalnum() else '-')
        elif unicodedata.category(c)[0] == 'M':          # mark left over after NFC
            out.append(c if out and not out[-1].isascii() else '')
        else:
            base = ''.join(b for b in unicodedata.normalize('NFKD', c) if not unicodedata.combining(b))
            if base and base.isascii():                  # é -> e, ﬁ -> fi, ² -> 2, full-width letters
                out.append(''.join(b if b.isalnum() else '-' for b in base.lower()))
            elif unicodedata.category(c)[0] == 'L' and not unicodedata.name(c, '').startswith('LATIN'):
                out.append(c)                            # other scripts
            else:
                out.append('-')                          # symbols, Latin letters without an ASCII form
    return re.sub(r'-+', '-', ''.join(out)).strip('-')


def generate_filename(title, max_words=None):
    """Generate a kebab-case filename from a title using the configured AI provider.
    Falls back to filtering title words by length if the AI call fails."""
    n = max_words or FILENAME_WORDS
    ai_prompt = f'Give me a 1 to {n} word kebab-case filename (no extension) for an article titled "{title}". Drop apostrophes instead of hyphenating them (O\'Hara -> ohara). Return ONLY the filename, nothing else.'

    def _clean(raw):
        name = raw.strip().lower().splitlines()[0]
        return _slug(name)

    if title and (AI_API_KEY or AI_LLM == 'ollama'):
        try:
            name = _clean(ai_request(ai_prompt, timeout=30))
            if name:
                return name
        except Exception:
            pass

    # Fallback: try Claude CLI
    if title and shutil.which('claude'):
        try:
            result = subprocess.run(
                ['claude', '-p', ai_prompt, '--output-format', 'text']
                + (['--model', AI_FALLBACK_MODEL] if AI_FALLBACK_MODEL else []),
                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30
            )
            name = _clean(result.stdout)
            if name:
                return name
        except Exception:
            pass

    # Fallback: filter words by decreasing minimum length until we get 3.
    # Transliterate accents first (e.g. "Rosé" -> "Rose") — plain
    # [a-zA-Z0-9] matching would otherwise silently truncate a word at its
    # first accented character.
    words = [w for w in _slug(title or '').split('-') if w]
    for min_len in (4, 3, 2, 0):
        filtered = [w.lower() for w in words if len(w) > min_len]
        if len(filtered) >= 3:
            return '-'.join(filtered[:3])

    return '-'.join(w.lower() for w in words[:3]) if words else 'untitled'


# Parses HTML that was fetched here with defuddle's own library, as the CLI parses a URL: with the
# page's address, which its site rules (extractors) and links go by. The CLI reads HTML from stdin
# without one.
_DEFUDDLE_PARSE = r"""
const [dist, url] = process.argv.slice(1);
const { Defuddle } = require(dist + '/node');
const { parseLinkedomHTML } = require(dist + '/utils/linkedom-compat');
let page = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', c => page += c).on('end', async () => {
  const r = await Defuddle(parseLinkedomHTML(page), url, { markdown: true, separateMarkdown: true });
  const keys = ['content', 'title', 'description', 'domain', 'favicon', 'image', 'language', 'metaTags',
                'parseTime', 'published', 'author', 'site', 'schemaOrgData', 'wordCount', 'contentMarkdown'];
  process.stdout.write(JSON.stringify(Object.fromEntries(keys.filter(k => r[k] !== undefined).map(k => [k, r[k]]))));
});
"""


@functools.cache
def _defuddle_dist():
    """The folder of the installed defuddle package's code (dist/), or None."""
    exe = shutil.which('defuddle')
    found = [os.path.dirname(os.path.realpath(exe))] if exe else []
    if not (found and os.path.isfile(os.path.join(found[0], 'node.js'))) and shutil.which('npm'):
        root = subprocess.run(['npm', 'root', '-g'], capture_output=True, text=True, timeout=30).stdout.strip()
        found.append(os.path.join(root, 'defuddle', 'dist'))
    return next((d for d in found if os.path.isfile(os.path.join(d, 'node.js'))), None)


def fetch_defuddle(url, user_agent=None, page=None):
    """Fetch a URL via defuddle CLI and return parsed JSON dict, or {} on failure.
    page: parse this HTML (fetched elsewhere) as the page at url instead."""
    dist = _defuddle_dist() if page is not None else None
    if dist and shutil.which('node'):
        cmd = ['node', '-e', _DEFUDDLE_PARSE, dist, url]
    else:
        if page is not None:   # without the library: the CLI, with a <base> tag for the links
            base = f'<base href="{html.escape(url)}">'
            page = re.sub(r'<head\b[^>]*>', lambda m: m.group(0) + base, page, count=1, flags=re.I) \
                   if re.search(r'<head\b', page, re.I) else base + page
        cmd = ['defuddle', 'parse', url if page is None else '-', '--json', '--md',
               *(['--user-agent', user_agent] if user_agent else [])]
    try:
        result = subprocess.run(cmd, input=page, capture_output=True, text=True, timeout=60)
        return json.loads(result.stdout)
    except Exception:
        return {}


def resolve_img_tags(html_str, base_url):
    """Convert <img> HTML tags to markdown image syntax with resolved absolute URLs.
    Call this before html_to_markdown so images survive the tag-stripping pass."""
    def _replace(m):
        src_m = re.search(r'src=["\']([^"\']+)["\']', m.group(0), re.IGNORECASE)
        alt_m = re.search(r'alt=["\']([^"\']*)["\']', m.group(0), re.IGNORECASE)
        if not src_m:
            return ''
        src = src_m.group(1)
        if src.startswith('data:'):
            return ''
        if not src.startswith(('http://', 'https://')):
            src = urljoin(base_url, src)
        alt = alt_m.group(1).strip() if alt_m else ''
        return f'\n![{alt}]({src})\n'
    return re.sub(r'<img[^>]*/?>',  _replace, html_str, flags=re.IGNORECASE)


def _image_type(path):
    """The real image type from the file's first bytes, whatever its name says:
    'jpg', 'png', 'gif', 'webp', 'avif', 'svg', 'bmp', 'tiff', 'heic', 'jxl', 'jp2', 'ico', 'psd',
    or 'pdf'/'eps' (vector figures, e.g. from LaTeX papers).
    Returns None if the file isn't an image (e.g. an HTML error page)."""
    try:
        with open(path, 'rb') as f:
            head = f.read(1024)
    except Exception:
        return None
    if head.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if head.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if head.startswith((b'GIF87a', b'GIF89a')):
        return 'gif'
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return 'webp'
    if head[4:8] == b'ftyp':                     # ISO media: AVIF and HEIC/HEIF share this container
        brands = head[8:12] + head[16:min(len(head), 64)]
        if b'avif' in brands or b'avis' in brands:
            return 'avif'
        if any(b in brands for b in (b'heic', b'heix', b'hevc', b'hevx', b'heim', b'heis', b'mif1', b'msf1')):
            return 'heic'
        return None
    if head.startswith((b'\xff\x0a', b'\x00\x00\x00\x0cJXL \r\n\x87\n')):
        return 'jxl'
    if head.startswith(b'\x00\x00\x00\x0cjP  \r\n\x87\n'):
        return 'jp2'
    if head.startswith((b'II*\x00', b'MM\x00*')):
        return 'tiff'
    if head.startswith(b'BM'):
        return 'bmp'
    if head.startswith(b'\x00\x00\x01\x00'):
        return 'ico'
    if head.startswith(b'8BPS'):
        return 'psd'
    if head.startswith(b'%PDF'):
        return 'pdf'
    if head.startswith((b'%!PS', b'\xc5\xd0\xd3\xc6')):
        return 'eps'
    text = head.lstrip(b'\xef\xbb\xbf \t\r\n').lower()
    if text.startswith(b'<') and b'<svg' in text and b'<html' not in text:
        return 'svg'
    return None


def _is_valid_image(path):
    """Check magic bytes to confirm the file is actually an image, not an HTML error page."""
    return _image_type(path) is not None


# Shown as they are in Obsidian everywhere (Mac and iPhone): only the extension is normalised
_KEEP_IMAGE_TYPES = {'jpg', 'png', 'gif', 'svg'}
# Converted to PNG or JPG; extension used if no converter is available
_CONVERT_IMAGE_TYPES = {'bmp': 'bmp', 'tiff': 'tif', 'heic': 'heic', 'jxl': 'jxl', 'jp2': 'jp2', 'ico': 'ico', 'psd': 'psd',
                        'webp': 'webp', 'avif': 'avif', 'pdf': 'pdf', 'eps': 'eps'}


def _compress_image(path):
    """Compress a saved image in-place using pngquant (PNG) or jpegoptim (JPEG).
    Skips silently if the required tool is not installed."""
    ext = os.path.splitext(path)[1].lower()
    if ext == '.png':
        if shutil.which('pngquant'):
            subprocess.run(
                ['pngquant', '--force', '--ext', '.png', '--quality=65-80', '--skip-if-larger', '--strip', path],
                capture_output=True
            )
    elif ext == '.jpg':
        if shutil.which('jpegoptim'):
            subprocess.run(
                ['jpegoptim', '--max=85', '--strip-all', path],
                capture_output=True
            )


def _rasterize(path, kind, out):
    """Render the first page of a PDF or EPS figure to a PNG at 200 dpi (sharp on retina screens).
    PDF: poppler's pdftocairo, Ghostscript, ImageMagick or macOS sips (72 dpi); EPS: Ghostscript or
    ImageMagick (which also uses Ghostscript). Returns True on success."""
    gs = shutil.which('gs') or shutil.which('gswin64c')
    magick = shutil.which('magick') or (shutil.which('convert') if os.name != 'nt' else None)
    attempts = []
    if kind == 'pdf' and shutil.which('pdftocairo'):
        attempts.append(['pdftocairo', '-png', '-r', '200', '-singlefile', '-f', '1', '-l', '1',
                         path, os.path.splitext(out)[0]])
    if gs:
        attempts.append([gs, '-q', '-dSAFER', '-dBATCH', '-dNOPAUSE', '-dEPSCrop', '-dUseCropBox',
                         '-dFirstPage=1', '-dLastPage=1', '-sDEVICE=png16m', '-r200', f'-sOutputFile={out}', path])
    if magick:
        # flatten onto white like a printed page: transparent figures would hide black text in dark mode
        attempts.append([magick, '-density', '200', f'{path}[0]', '-background', 'white', '-alpha', 'remove', '-alpha', 'off', out])
    if kind == 'pdf' and shutil.which('sips'):
        attempts.append(['sips', '-s', 'format', 'png', path, '--out', out])
    for cmd in attempts:
        r = subprocess.run(cmd, capture_output=True)
        if r.returncode == 0 and _image_type(out) == 'png':
            return True
    return False


def _convert_image(path, base):
    """Convert a BMP/TIFF/HEIC/JPEG XL/JPEG 2000/ICO/PSD file to base.png or base.jpg; returns the new path,
    or None without a converter (sips on macOS, else ImageMagick).

    Transparency → PNG (JPG can't store it). Otherwise both are made (and compressed, if enabled) and
    the smaller one is kept: graphics, screenshots and text compress far better as PNG, photos as JPG.
    PDF/EPS figures are first rendered to a PNG (_rasterize), which then goes through the same choice."""
    kind = _image_type(path)
    if kind in ('pdf', 'eps'):
        raster = base + '.render.png'
        if not _rasterize(path, kind, raster):
            if kind == 'eps' and not (shutil.which('gs') or shutil.which('gswin64c') or shutil.which('magick')):
                print('WARNING: an EPS figure was not converted: it needs Ghostscript '
                      '(macOS: brew install ghostscript); the note keeps a link to it.', file=sys.stderr)
            return None
        best = _convert_image(raster, base)
        if not best:                     # no sips/ImageMagick to compare formats: the PNG is fine
            best = base + '.png'
            os.replace(raster, best)
            if ENABLE_IMAGE_COMPRESSION:
                _compress_image(best)
        os.unlink(path)
        return best
    # ImageMagick 7 is 'magick', 6 is 'convert' — but never on Windows, where convert.exe is the
    # system tool that converts FAT drives to NTFS
    magick = shutil.which('magick') or (shutil.which('convert') if os.name != 'nt' else None)
    if shutil.which('sips'):
        def to(fmt, out):
            # top quality when compression follows; otherwise a sensible quality straight away
            q = 'best' if ENABLE_IMAGE_COMPRESSION else 'high'
            opts = ['-s', 'formatOptions', q] if fmt == 'jpeg' else []
            r = subprocess.run(['sips', '-s', 'format', fmt, *opts, path, '--out', out], capture_output=True)
            return r.returncode == 0 and _image_type(out) is not None
        r = subprocess.run(['sips', '-g', 'hasAlpha', path], capture_output=True, text=True)
        transparent = 'hasAlpha: yes' in r.stdout
    elif magick:
        def to(fmt, out):
            q = '100' if ENABLE_IMAGE_COMPRESSION else '85'
            r = subprocess.run([magick, f'{path}[0]', *(['-quality', q] if fmt == 'jpeg' else []), out],
                               capture_output=True)
            return r.returncode == 0 and _image_type(out) is not None
        r = subprocess.run([magick, f'{path}[0]', '-format', '%[opaque]', 'info:'], capture_output=True, text=True)
        transparent = r.stdout.strip().lower() == 'false'
    else:
        return None

    candidates = []
    for fmt, ext in ([('png', '.png')] if transparent else [('png', '.png'), ('jpeg', '.jpg')]):
        out = base + ext
        if out != path and to(fmt, out):
            if ENABLE_IMAGE_COMPRESSION:
                _compress_image(out)
            candidates.append(out)
    if not candidates:
        return None
    best = min(candidates, key=os.path.getsize)
    for c in candidates:
        if c != best:
            os.unlink(c)
    os.unlink(path)
    return best


def finalize_image(path):
    """Give a saved image its final form and return its new path (None if it isn't an image).

    The type comes from the file's contents, not its name. JPG, PNG, SVG and GIF keep their
    format; everything else, including WebP, AVIF and PDF/EPS figures, is converted to PNG or JPG (see
    _convert_image). The extension is normalised (lowercase, .jpeg/.jfif → .jpg, real type over a
    wrong or missing one), then the image is compressed if ENABLE_IMAGE_COMPRESSION is on.
    """
    kind = _image_type(path)
    if kind is None:
        return None
    base = os.path.splitext(path)[0]
    if kind in _CONVERT_IMAGE_TYPES:
        converted = _convert_image(path, base)
        if converted:
            return converted
        needs = {'eps': 'Ghostscript (brew install ghostscript)',
                 'pdf': 'poppler (brew install poppler), Ghostscript, ImageMagick or macOS sips'}.get(kind, 'macOS sips or ImageMagick')
        print(f'WARNING: {os.path.basename(path)} is {kind.upper()} and could not be converted to PNG/JPG '
              f'(needs {needs}) — kept as is.', file=sys.stderr)
        new = f'{base}.{_CONVERT_IMAGE_TYPES[kind]}'
    else:
        new = f'{base}.{kind}'
    if new != path:
        os.replace(path, new)
    if ENABLE_IMAGE_COMPRESSION:
        _compress_image(new)
    return new


def _find_image(images_dict, src):
    """The images_dict entry for an image reference. Tries the exact path, the path without './',
    the file name, then the name without its extension (LaTeX's \\includegraphics often omits it),
    preferring formats that need no conversion."""
    if not images_dict:
        return None
    ref = src.split('?')[0].split('#')[0]
    while ref.startswith('./'):
        ref = ref[2:]
    for key in (src, ref):
        if key in images_dict:
            return images_dict[key]
    name = os.path.basename(ref)
    same_name = [k for k in images_dict if os.path.basename(k) == name]
    if same_name:
        return images_dict[min(same_name, key=len)]
    order = ['.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.pdf', '.eps', '.ps']
    rank = lambda k: order.index(os.path.splitext(k)[1].lower()) if os.path.splitext(k)[1].lower() in order else len(order)
    stem = os.path.splitext(name)[0].lower()
    for match in (lambda k: os.path.splitext(k)[0] == ref,
                  lambda k: os.path.splitext(os.path.basename(k))[0] == name,
                  # LaTeX on Windows and macOS ignores case: \includegraphics{kurtosis} finds kurtosis.PNG
                  lambda k: os.path.splitext(os.path.basename(k))[0].lower() in (name.lower(), stem)):
        hits = [k for k in images_dict if match(k)]
        if hits:
            return images_dict[min(hits, key=rank)]
    return None


IMAGE_HEADERS = {'Accept': 'image/avif,image/webp,image/*,*/*;q=0.8', 'Sec-Fetch-Dest': 'image',
                 'Sec-Fetch-Mode': 'no-cors'}   # what a browser sends for an <img>

# Safari's (WebKit's) disk cache: one record per resource, named by a hash of its key, under
# Records/<partition>/Resource/. A record holds the key (type 'Resource', then the URL, each a string:
# 4-byte length, 1 byte 8-bit flag, the characters), the response (URL, MIME type, 8-byte content
# length, headers) and the body at its end; a larger body sits beside it in <record>-blob.
SAFARI_CACHES = ['~/Library/Containers/com.apple.Safari/Data/Library/Caches/com.apple.Safari/WebKitCache',
                 '~/Library/Caches/com.apple.Safari/WebKitCache']


def _webkit_string(d, i):
    """(string, end) of the WebKit-encoded string at d[i], or (None, i)."""
    n = int.from_bytes(d[i:i + 4], 'little')
    if n == 0xFFFFFFFF or i + 5 + n > len(d):
        return None, i
    eight_bit = d[i + 4]
    end = i + 5 + (n if eight_bit else 2 * n)
    return d[i + 5:end].decode('latin-1' if eight_bit else 'utf-16-le', errors='replace'), end


def _cache_key(url):
    """url as the cache is searched by: without its scheme, www., trailing slash and fragment."""
    p = urlparse(url)
    return p.netloc.lower().removeprefix('www.'), p.path.rstrip('/'), p.query


def browser_cache(urls):
    """{url: bytes} of the urls that Safari has in its cache (macOS): a page the user just opened,
    or its images, that the site refuses to scripts."""
    want, found = {_cache_key(u): u for u in urls}, {}
    records = [f for c in SAFARI_CACHES for f in glob.glob(os.path.join(os.path.expanduser(c), 'Version *',
                                                                           'Records', '*', 'Resource', '*'))
               if not f.endswith('-blob')]
    for path in sorted(records, key=lambda f: os.path.getmtime(f) if os.path.exists(f) else 0):   # newest wins
        try:
            with open(path, 'rb') as f:
                d = f.read()
            i = d.find(b'Resource')
            url, end = _webkit_string(d, i + len(b'Resource')) if i >= 0 else (None, 0)
            if not url or _cache_key(url) not in want:
                continue
            asked = want[_cache_key(url)]
            if os.path.exists(path + '-blob'):
                with open(path + '-blob', 'rb') as f:
                    found[asked] = f.read()
                continue
            # Inline body: the last <content length> bytes, after the response's URL and MIME type
            j = d.find(url.encode('latin-1', errors='replace'), end)
            _, j = _webkit_string(d, j - 5) if j >= 5 else (None, 0)
            _, j = _webkit_string(d, j) if j else (None, 0)
            size = int.from_bytes(d[j:j + 8], 'little', signed=True) if j else 0
            if 0 < size < len(d):
                found[asked] = d[-size:]
        except OSError:
            continue
    return found


def _local_copy(src, copies):
    """The bytes of src in copies ({url: bytes}): by its URL, else by its file name when only one
    copy has that name (a saved page's image may be named by a different, e.g. srcset, URL)."""
    if src in copies:
        return copies[src]
    name = lambda u: unquote(urlparse(u).path.rsplit('/', 1)[-1])
    same = [data for url, data in copies.items() if name(url) and name(url) == name(src)]
    return same[0] if len(same) == 1 else None


def download_images(content, docs_dir, filename_base, images_dict=None, source_url=None, copies=None,
                    number_from=1):
    """Save all images referenced in content to img/[filename_base]-NNN.ext.

    Handles two source types:
    - https:// URLs  → a local copy (copies: the images of a saved page), else plain curl, else the
      same ladder as pages (fetched like your browser, like Chrome, …, Safari's cache, then archived
      copies of the image), with a browser's image headers and the page (source_url) as Referer
    - local filenames → decoded from base64 in images_dict (Datalab output)

    Each file is saved under a temporary name, then finalize_image() picks its real type,
    format and extension and compresses it. Images that can't be got keep their link, with a
    WARNING. Downloads run IMAGE_JOBS at a time. Saved images are numbered from number_from.
    Returns updated content with rewritten img/ paths.
    """
    # The source may contain escaped parentheses (\( \)) and be followed by a "title"
    pattern = re.compile(r'!\[(.*?)\]\(((?:\\.|[^)\\])+?)(?:\s+"[^"]*")?\)', re.DOTALL)
    if not pattern.search(content):
        return content

    img_dir = os.path.join(docs_dir, 'img')
    _src = lambda m: re.sub(r'\\([()])', r'\1', m.group(2))
    # Unique sources in page order; skip inline data, already-local files, and video embeds (YouTube / vid/)
    srcs = list(dict.fromkeys(src for src in map(_src, pattern.finditer(content))
                              if not (src.startswith(('data:', 'img/', 'vid/')) or is_youtube(src))))
    if not srcs:
        return content
    # Create img/ only once there is a real image to save
    os.makedirs(img_dir, exist_ok=True)
    copies = copies or {}
    headers = IMAGE_HEADERS | ({'Referer': source_url} if source_url else {})
    failed = {}   # src → why it couldn't be got (what the site answered)

    def fetch(i, src):
        """Save one image under a temporary name; returns its final path, or None."""
        tmp_path = os.path.join(img_dir, f'.{filename_base}-{i}.download')
        final = None
        if src.startswith('http'):
            def _write(data):
                with open(tmp_path, 'wb') as f:
                    f.write(data)
                return _is_valid_image(tmp_path) or None

            try:
                local = _local_copy(src, copies)
                ok = (local and _write(local)) or \
                    (curl(src, '-o', tmp_path, max_time=30).returncode == 0 and os.path.exists(tmp_path)
                     and _is_valid_image(tmp_path)) or \
                    ladder(src, lambda got: _write(got['body']), IMAGE_ARCHIVE_STEPS, 30, headers=headers, quiet=True)
                if ok:
                    final = finalize_image(tmp_path)
                else:
                    failed[src] = next(iter(_REFUSED.get(src) or []), ': not found or not an image').split(': ', 1)[1]
            except Exception:
                final = None
                failed[src] = 'error'
        elif images_dict:
            # Decode from base64 dict (Datalab or arXiv)
            # Exact path first, then file name, then name without extension (see _find_image)
            raw = _find_image(images_dict, src)
            if raw is not None:
                try:
                    data = raw.split(',', 1)[1] if ',' in raw else raw
                    with open(tmp_path, 'wb') as f:
                        f.write(base64.b64decode(data))
                    final = finalize_image(tmp_path)
                except Exception:
                    final = None
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)   # failed download, or not an image
        if final and _is_blank_image(final):
            os.unlink(final)
            return 'blank'
        return final

    with ThreadPoolExecutor(max(1, IMAGE_JOBS)) as ex:
        finals = list(ex.map(fetch, range(len(srcs)), srcs))
    # The page in a hidden Safari window (now, or already for the page itself): its images from Safari's cache
    if failed and source_url and (source_url in _SAFARI_LOADED or safari_load(source_url)):
        cached = cache_wait(list(failed))
        print(f'From Safari\'s cache: {len(cached)} of {len(failed)} images', file=sys.stderr, flush=True)
        copies.update(cached)
        for i, src in enumerate(srcs):
            if src in copies and failed.pop(src, None):
                finals[i] = fetch(i, src)
    if failed:
        reasons = ', '.join(f'{n}× {r}' for r, n in collections.Counter(failed.values()).most_common())
        note = os.path.join(docs_dir, f'{filename_base}.md')
        print(f'WARNING: {len(failed)} of {len(srcs)} images could not be got ({reasons}); they stay as links '
              f'to the website.' + ('' if sys.platform != 'darwin' else
              ' They weren\'t in Safari\'s cache either, also not after loading the page in a hidden Safari '
              'window.' if source_url in _SAFARI_LOADED else
              f' They aren\'t in Safari\'s cache either: open {source_url or "the page"} in Safari and scroll '
              f'through it so all its images load, then run: defuddle.py --retry-images {shlex.quote(note)}'), file=sys.stderr)

    # Number the saved images in page order; failed ones keep their link and leave no gap
    seen = {}   # original src → local_name
    blank = {src for src, final in zip(srcs, finals) if final == 'blank'}
    for src, final in zip(srcs, finals):
        if final and final != 'blank':
            seen[src] = f'{filename_base}-{len(seen) + number_from:03d}{os.path.splitext(final)[1]}'
            os.replace(final, os.path.join(img_dir, seen[src]))
    content = pattern.sub(lambda m: '' if _src(m) in blank else
                          f'![{m.group(1)}](img/{seen[_src(m)]})' if _src(m) in seen else m.group(0), content)
    if blank:
        print(f'Left out {len(blank)} blank image{"s" if len(blank) > 1 else ""}', file=sys.stderr)
    saved = [os.path.join(img_dir, n) for n in seen.values()]
    shrink = ENABLE_IMAGE_COMPRESSION and (GRAYSCALE_FIGURES or COLOR_FIGURES)
    if saved and (shrink or INVERT_FIGURES):
        # Colour charts only from PDFs (images_dict): a web page's coloured logos and screenshots look alike
        changed, invert = optimize_figures(saved, shrink and GRAYSCALE_FIGURES, shrink and COLOR_FIGURES,
                                           INVERT_FIGURES, bool(images_dict))
        for old, new in changed.items():
            content = content.replace(f'(img/{os.path.basename(old)})', f'(img/{os.path.basename(new)})')
        for path in invert:
            content = content.replace(f'(img/{os.path.basename(path)})', f'(img/{os.path.basename(path)}#invert)')
    # Don't leave an empty img/ behind when every download failed
    if os.path.isdir(img_dir) and not os.listdir(img_dir):
        os.rmdir(img_dir)
    return content


def html_to_markdown(html_str):
    """Convert HTML to rough markdown, preserving headings, code blocks, and paragraph breaks.

    If the HTML already contains raw markdown (detected via backtick fences), all HTML→markdown
    conversions are skipped — headings, lists, code blocks are already correct. Only HTML tags
    are stripped and entities unescaped. This handles sites that embed pre-rendered markdown
    for bots (e.g. VitePress preload divs) and avoids duplicate/conflicting content.
    """
    # Always remove noise elements first (head strips <title> text, nav/header/footer strips chrome)
    html_str = re.sub(r'<(head|style|script|nav|header|footer)[^>]*>.*?</\1>', '', html_str, flags=re.DOTALL | re.IGNORECASE)

    # Finished code blocks are set aside until the end: once unescaped, text like ">_<" in a
    # plain-text guide would otherwise be taken for a tag and everything up to the next ">" stripped
    fences = []

    def stash_fence(m):
        fences.append('\n\n```\n' + html.unescape(re.sub(r'<[^>]+>', '', m.group(1))).strip() + '\n```\n')
        return f'\x00{len(fences) - 1}\x00'

    # Only fences outside <pre> mean the page embeds raw markdown; a ``` inside a code sample doesn't
    if '```' in re.sub(r'<pre[^>]*>.*?</pre>', '', html_str, flags=re.DOTALL | re.IGNORECASE):
        # Content is already markdown — strip HTML tags only, preserving the markdown structure
        html_str = re.sub(r'<pre[^>]*>.*?</pre>', '', html_str, flags=re.DOTALL | re.IGNORECASE)
        html_str = re.sub(r'<[^>]+>', '', html_str)
    else:
        # Pure HTML — convert structure to markdown
        for n in range(1, 7):
            html_str = re.sub(
                rf'<h{n}[^>]*>(.*?)</h{n}>',
                lambda m, n=n: '\n\n' + '#' * n + ' ' + re.sub(r'<[^>]+>', '', m.group(1)).strip() + '\n',
                html_str, flags=re.IGNORECASE | re.DOTALL
            )
        html_str = re.sub(
            r'<pre[^>]*>(?:<code[^>]*>)?(.*?)(?:</code>)?</pre>',
            stash_fence, html_str, flags=re.DOTALL | re.IGNORECASE
        )
        html_str = re.sub(
            r'<code[^>]*>(.*?)</code>',
            lambda m: '`' + re.sub(r'<[^>]+>', '', m.group(1)) + '`',
            html_str, flags=re.DOTALL | re.IGNORECASE
        )
        html_str = re.sub(r'</?(?:p|br|li|div|tr|blockquote)[^>]*/?>',
                          '\n', html_str, flags=re.IGNORECASE)
        html_str = re.sub(r'<[^>]+>', '', html_str)

    html_str = html.unescape(html_str)
    html_str = re.sub(r'\x00(\d+)\x00', lambda m: fences[int(m.group(1))], html_str)
    # Collapse whitespace outside code fences only (preserve indentation inside)
    lines = html_str.split('\n')
    in_fence = False
    cleaned = []
    for line in lines:
        if line.startswith('```'):
            in_fence = not in_fence
            cleaned.append(line)
        elif in_fence:
            cleaned.append(line)
        else:
            cleaned.append(re.sub(r'[ \t]+', ' ', line))
    html_str = '\n'.join(cleaned)
    html_str = re.sub(r'\n{3,}', '\n\n', html_str)
    return html_str.strip()


def html_as_markdown(page, url):
    """A page's HTML converted to markdown by stripping its scripts and tags, for pages the parser
    finds nothing in (plain text served as HTML, odd markup). A defuddle-style dict."""
    raw = resolve_img_tags(page, url)
    # Prefer <title> (browser tab, more descriptive) over <h1> (often too generic)
    title_m = re.search(r'<title[^>]*>(.*?)</title>', raw, re.IGNORECASE | re.DOTALL)
    title = html.unescape(re.sub(r'<[^>]+>', '', title_m.group(1))).strip() if title_m else ''
    if not title:
        h1_m = re.search(r'<h1[^>]*>(.*?)</h1>', raw, re.IGNORECASE | re.DOTALL)
        if h1_m:
            title = html.unescape(re.sub(r'<[^>]+>', '', h1_m.group(1))).strip()
    content = html_to_markdown(raw)
    return {'content': content, 'wordCount': len(content.split()), 'title': title,
            'site': re.sub(r'^www\.', '', urlparse(url).netloc), 'author': '', 'published': ''}


def resolve_wikilink_images(content, url):
    """Replace Obsidian ![[image.ext]] wikilinks with real URLs.
    Fetches the page with a browser UA to extract <img> src attributes and map them by filename."""
    wikilink_pattern = re.compile(r'!\[\[([^\]]+\.(?:png|jpg|jpeg|gif|webp|svg|avif))\]\]', re.IGNORECASE)
    if not wikilink_pattern.search(content):
        return content
    try:
        result = curl(url, '-A', BROWSER_UA, max_time=25)
        html_str = result.stdout.decode('utf-8', errors='replace')
        img_map = {}
        for img_m in re.finditer(r'<img[^>]*/?>',  html_str, re.IGNORECASE):
            src_m = re.search(r'src=["\']([^"\']+)["\']', img_m.group(0), re.IGNORECASE)
            if src_m:
                src = src_m.group(1)
                if src.startswith('data:'):
                    continue
                if not src.startswith(('http://', 'https://')):
                    src = urljoin(url, src)
                filename = os.path.basename(urlparse(src).path).lower()
                if filename:
                    img_map[filename] = src
        def _replace(m):
            filename = m.group(1)
            resolved = img_map.get(filename.lower())
            return f'![{filename}]({resolved})' if resolved else m.group(0)
        return wikilink_pattern.sub(_replace, content)
    except Exception:
        return content


_ARCHIVE_HOST = re.compile(r'https?://(?:web\.archive\.org|arquivo\.pt|archive\.(?:is|ph|today|li|vn|md|fo))/')


def _names_site(text, host, only=False):
    """Whether text names the site at host: its domain's name in it (Wikipedia for
    en.wikipedia.org) or its initials (Dictionary of Irish Biography for dib.ie). only: text is
    nothing but that name."""
    words = re.findall(r'[^\W_]+', text.lower())
    name = re.sub(r'^www\d?\.', '', host.lower()).split('.')
    while len(name) > 2 and name[-2] in ('co', 'com', 'org', 'net', 'ac', 'gov', 'edu'):   # bbc.co.uk
        name.pop()
    name = name[-2] if len(name) > 1 else name[0]
    initials = ''.join(w[0] for w in words if w not in ('of', 'the', 'and', 'for', 'de', 'la'))
    joined = ''.join(words)
    return len(name) > 1 and (name in (joined, initials) if only else name in joined or name == initials)


def parse_page(page, url, original=None):
    """A fetched page parsed like a live one, so only the real content is kept: page is its HTML
    (or plain text), url where it came from (its links and the parser's site rules go by it),
    original the live link when url is an archived copy. The script-strip conversion only when
    the parser finds nothing usable. In an archived copy, links into the archive point to the live
    page again; archived images keep their snapshot URL (the original may be gone). archive.is
    copies lose its header and scroll footer."""
    archived, original = bool(_ARCHIVE_HOST.match(url)), original or url
    d = fetch_defuddle(url, page=page)
    if not usable(d):
        stripped = html_as_markdown(page, url)
        d = stripped if stripped['wordCount'] > d.get('wordCount', 0) else d
    if not d:
        return {}
    d = dict(d)
    content = d.get('content') or ''
    if archived:
        content = re.sub(r'(!\[[^\]]*\]\()?' + _ARCHIVE_PREFIX.pattern, lambda m: m.group(0) if m.group(1) else '', content)
        # the page's relative links, resolved against the archive's own address: back to the site
        site = '{0.scheme}://{0.netloc}/'.format(urlparse(original))
        content = re.sub(r'\]\(https?://(?:web\.archive\.org|arquivo\.pt)/(?!web/|wayback/|noFrame/)', '](' + site, content)
    d['content'] = resolve_wikilink_images(content, original)
    d['wordCount'] = len(d['content'].split())
    host = urlparse(original).netloc
    if d.get('site') and _names_site(d.get('title', ''), host, only=True) and not _names_site(d['site'], host):
        d['title'], d['site'] = d['site'], d['title']   # 'Boyle, Roger | Dictionary of Irish Biography', split the wrong way
    if not d.get('site') or 'archive' in d['site'].lower():
        d['site'] = re.sub(r'^www\.', '', urlparse(original).netloc)
    if re.match(r'https?://archive\.(?:is|ph|today|li|vn|md|fo)/', url):
        d = clean_archive_content(d, original)
    return d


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
        got = json.loads(r.stdout)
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
    if major and not re.match(family + major + ('' if family == 'safari' else r'(?!\d)'), got['profile']) \
            and not _browser_warned:
        _browser_warned.append(1)
        print(f'Note: curl_cffi has no {family} {major} profile yet; using {got["profile"]}.', file=sys.stderr)
    return None if 'error' in got else _got(got['status'], got['url'], got['headers'], body)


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
        if curl(BPC_SOURCE_URL, '-o', path, max_time=120).returncode or not os.path.exists(path):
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


def declared_words(d, page=''):
    """The article length the page states (schema.org wordCount), or 0."""
    found = re.findall(r'"wordCount"\s*:\s*"?(\d+)', (page or '') + json.dumps(d.get('schemaOrgData') or ''))
    return max(map(int, found), default=0)


_TABLE_SEP = re.compile(r'^\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$')
_LIST_START = re.compile(r'([-*+]|\d+[.)])\s')


def tidy_source_md(content):
    """Repair hand-written site markdown that Obsidian won't render (e.g. Databento docs):
    tables without a header separator row, links padded as [ text ]( url ), and
    paragraph continuation lines with stray leading spaces."""
    content = re.sub(r'\[[ \t]+([^\]\n]*?)[ \t]*\]\([ \t]*([^\s)]+)[ \t]*\)', r'[\1](\2)', content)
    content = re.sub(r'\[([^\]\n]*?)[ \t]+\]\(([^\s)]+)\)', r'[\1](\2)', content)
    out, in_fence = [], False
    for line in content.split('\n'):
        prev = out[-1] if out else ''
        if line.lstrip().startswith(('```', '~~~')):
            in_fence = not in_fence
        elif not in_fence:
            # First row of a table block: add the separator row if the source has none
            if (prev.startswith('|') and not (len(out) > 1 and out[-2].startswith('|'))
                    and line.startswith('|') and not _TABLE_SEP.match(line)):
                out.append('| ' + ' | '.join('---' for _ in prev.strip().strip('|').split('|')) + ' |')
            # Indented continuation of a plain paragraph line
            elif (line[:1] == ' ' and line.strip() and prev.strip() and prev[:1] not in ' \t|>#'
                    and not _LIST_START.match(prev) and not _LIST_START.match(line.lstrip())):
                line = line.lstrip()
        out.append(line)
    return '\n'.join(out)


def md_source(url, got):
    """The page's raw .md source, fetched by the step that got the page (got): {page}.md
    (Databento, ReadMe e.g. Alpaca, and other docs platforms serve it there, linked or not), else
    Obsidian Publish's preloadPage source. Resolves wikilink images using the same base path.
    Returns a defuddle-style dict or None."""
    try:
        raw, final_url = got_text(got), got['url']

        # Only the page's own source: docs sites also link other pages' .md files (and paywall
        # redirect pages random GitHub/CDN ones). Error pages are rejected below.
        original_netloc = urlparse(url).netloc
        own_md = (final_url or url).split('#')[0].split('?')[0].rstrip('/') + '.md'
        publish_md = re.findall(r'preloadPage=\w+\("(https://[^"]+\.md)"\)', raw)

        # Fetch the raw .md file (an HTML error page is not markdown)
        for md_url in [own_md] + publish_md[:1]:
            md = got['get'](md_url, 25)
            if md and md['status'] == 200 and 'html' not in md['headers'].get('content-type', '') \
                    and not is_pdf(md):
                body = got_text(md)
                break
        else:
            return None
        content = tidy_source_md(re.sub(r'\A---\n.*?\n---\n', '', body.strip(), flags=re.S))
        if not content or len(content.split()) < MIN_WORDS:
            return None
        # A page built mostly from code (e.g. Databento's API reference) can have a .md source
        # with only a snippet: then the page itself is the better source
        page_text = re.sub(r'<[^>]+>', ' ', re.sub(r'(?is)<(script|style|svg)\b.*?</\1>', ' ', raw))
        if len(content.split()) < 0.1 * len(page_text.split()):
            return None
        # Links to sibling pages' .md sources → the pages themselves
        if md_url == own_md:
            content = re.sub(r'(\]\(https?://' + re.escape(original_netloc) + r'/[^)\s#]+?)\.md(?=[)#])',
                             r'\1', content)

        # Relative image links → the page's own copy of the image (docs builds rename them, e.g.
        # Docusaurus's name-<hash>.png), else the address relative to the .md file
        page_imgs = {}
        for s in re.findall(r'<img\b[^>]*?\bsrc=["\']?([^"\'\s>]+)', raw, re.I):
            s = urljoin(final_url or url, html.unescape(s))
            page_imgs.setdefault(unquote(urlparse(s).path.rsplit('/', 1)[-1]), s)

        def _absolute(m):
            src = m.group(2)
            if urlparse(src).scheme or src.startswith(('//', '#')):
                return m.group(0)
            name = unquote(src.split('#')[0].split('?')[0].rsplit('/', 1)[-1])
            stem, ext = os.path.splitext(name)
            hashed = re.compile(re.escape(stem) + r'-[0-9a-f]{6,}' + re.escape(ext), re.I)
            found = page_imgs.get(name) or next((v for k, v in page_imgs.items() if hashed.fullmatch(k)), None)
            return m.group(1) + (found or urljoin(md_url, src))
        content = re.sub(r'(!\[[^\]]*\]\()([^)\s]+)', _absolute, content)

        # Resolve ![[image.ext]] wikilinks using base path + Assets/
        base_m = re.match(r'(https?://[^/]+/[^/]+/[a-f0-9]+/)', md_url)
        if base_m:
            assets_base = base_m.group(1) + 'Assets/'
            content = re.sub(
                r'!\[\[([^\]]+\.(?:png|jpg|jpeg|gif|webp|svg|avif))\]\]',
                lambda m: f'![{m.group(1)}]({assets_base}{quote(m.group(1), safe="")})',
                content, flags=re.IGNORECASE
            )

        # Extract title from first # heading outside code blocks (a "# comment" in code is not one)
        title_m = next((m for m in re.finditer(r'^#\s+(.+)$', content, re.MULTILINE)
                        if content[:m.start()].count('```') % 2 == 0), None)
        title = title_m.group(1).strip() if title_m else unquote(md_url.rsplit('/', 1)[1][:-3])
        title = re.sub(r'\\([_*])', r'\1', title)   # plain text; md_title escapes it again
        # Strip the leading # heading from content (build_article re-adds it), plus a short
        # preamble before it (e.g. "Source: {url}"), but never real body text
        if title_m:
            before = content[:title_m.start()]
            rest = content[title_m.end():].lstrip()
            content = before.rstrip() + '\n\n' + rest if len(before.split()) > 10 else rest

        netloc = urlparse(url).netloc
        return {
            'content': content,
            'wordCount': len(content.split()),
            'title': title,
            'site': re.sub(r'^www\.', '', netloc),
            'author': '',
            'published': '',
        }
    except Exception:
        return None


def wayback_snapshot(url):
    """Return the most recent Wayback Machine snapshot URL, or None."""
    try:
        api = f'https://archive.org/wayback/available?url={quote(url, safe="")}'
        result = curl(api, max_time=10, text=True, follow=False)
        data = json.loads(result.stdout)
        snapshot = data.get('archived_snapshots', {}).get('closest', {})
        if snapshot.get('available'):
            return snapshot['url']
    except Exception:
        pass
    return None


def clean_archive_content(d, original_url):
    """Remove archive.is artifacts and restore original metadata."""
    content = d.get('content', '')
    # Remove leading archive.is header table
    content = re.sub(r'^<table>.*?</table>\s*', '', content, flags=re.DOTALL)
    # Strip archive.is URL prefix: https://archive.is/o/ID/https://... → https://...
    content = re.sub(r'https://archive\.is/o/[A-Za-z0-9]+/', '', content)
    # Remove archive.is scroll-position footer: [0%](url) [10%](url) ... [100%](url)
    content = re.sub(r'\n\[0%\].*', '', content, flags=re.DOTALL)
    d = dict(d)
    d['content'] = content.strip()
    # Restore site from original URL domain
    netloc = urlparse(original_url).netloc
    d['site'] = re.sub(r'^www\.', '', netloc)
    # Clear author/published — archive.is values are unreliable
    if 'archive' in (d.get('author') or '').lower():
        d['author'] = ''
    d['published'] = ''
    return d


def archive_is_snapshot(url):
    """Return the most recent archive.is snapshot URL if one exists, or None."""
    try:
        result = curl(f'https://archive.is/newest/{url}', '-I', max_time=10, text=True, follow=False)
        for line in result.stdout.split('\n'):
            if line.lower().startswith('location:'):
                loc = line.split(':', 1)[1].strip()
                # Matches both https://archive.is/AbCdE and https://archive.is/20260101120000/https://...
                if re.match(r'https://archive\.is/[A-Za-z0-9]', loc):
                    return loc
    except Exception:
        pass
    return None


def archive_is_save(url):
    """Submit URL to archive.is and return snapshot URL, or None."""
    try:
        result = curl('https://archive.is/submit/', '-D', '-', '-o', '/dev/null', '-X', 'POST', '-d', f'url={quote(url, safe="")}&anyway=1', max_time=85, text=True, follow=False)
        for line in result.stdout.split('\n'):
            line = line.strip()
            if line.lower().startswith('location:'):
                loc = line.split(':', 1)[1].strip()
                if 'archive.is/' in loc:
                    return loc
            if line.lower().startswith('refresh:') and 'url=' in line.lower():
                return line.split('url=', 1)[1].strip()
    except Exception:
        pass
    return None


def wayback_save(url):
    """Ask the Wayback Machine for a fresh snapshot (Save Page Now) and return its URL, or None.
    Needs INTERNET_ARCHIVE_API_KEY. A snapshot from the last day is returned instead of a new capture."""
    if not INTERNET_ARCHIVE_API_KEY:
        return None
    # --location-trusted: curl drops the Authorization header on redirects otherwise
    auth = ('-H', f'Authorization: LOW {INTERNET_ARCHIVE_API_KEY}', '-H', 'Accept: application/json', '--location-trusted')
    print('Saving a fresh Wayback Machine snapshot...', file=sys.stderr, flush=True)
    try:
        r = json.loads(curl('https://web.archive.org/save', *auth, '--data-urlencode', f'url={url}',
                            '-d', 'if_not_archived_within=1d', max_time=60, text=True).stdout)
        job, deadline = r.get('job_id'), time.time() + WAYBACK_SAVE_WAIT
        while job and time.time() < deadline:
            time.sleep(3)
            r = json.loads(curl(f'https://web.archive.org/save/status/{job}', *auth, max_time=20, text=True).stdout)
            if r.get('status') == 'success':
                return f"https://web.archive.org/web/{r['timestamp']}/{r['original_url']}"
            if r.get('status') != 'pending':
                break
        print(f"Save Page Now failed: {r.get('message') or r.get('status_ext') or 'no snapshot in time'}",
              file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass
    return None


def common_crawl_page(url):
    """The newest copy of url in the last COMMON_CRAWL_INDEXES Common Crawl crawls, as (content
    type, bytes), or None. The index lists where the page sits in a crawl file; only that record
    is downloaded."""
    if COMMON_CRAWL_INDEXES <= 0:
        return None
    try:
        crawls = json.loads(curl('https://index.commoncrawl.org/collinfo.json', max_time=15, text=True).stdout)
        for crawl in crawls[:COMMON_CRAWL_INDEXES]:
            r = curl(crawl['cdx-api'], '-G', '--data-urlencode', f'url={url}', '-d', 'output=json',
                     '-d', 'filter==status:200', max_time=20, text=True)
            hits = [h for h in (json.loads(x) for x in r.stdout.splitlines() if x.startswith('{')) if 'offset' in h]
            if not hits:
                continue                                  # not in this crawl (or the index is busy)
            hit = hits[-1]
            start = int(hit['offset'])
            raw = curl('https://data.commoncrawl.org/' + hit['filename'], '-r',
                       f"{start}-{start + int(hit['length']) - 1}", max_time=30).stdout
            _, head, body = gzip.decompress(raw).split(b'\r\n\r\n', 2)   # WARC header, HTTP header, page
            ctype = re.search(rb'(?im)^content-type:\s*([^\r\n]+)', head)
            return (ctype.group(1).decode('latin-1') if ctype else ''), body
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, EOFError):
        pass
    return None


def arquivo_snapshot(url):
    """The newest Arquivo.pt snapshot URL of url, or None."""
    try:
        r = curl('https://arquivo.pt/textsearch', '-G', '--data-urlencode', f'versionHistory={url}',
                 '-d', 'maxItems=1', max_time=20, text=True)
        items = json.loads(r.stdout).get('response_items') or []
        if items:
            return f"https://arquivo.pt/wayback/{items[0]['tstamp']}/{items[0].get('originalURL') or url}"
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass
    return None


# ─── Getting a link: one ladder for pages and PDFs ────────────────────────────
#
# Every page or PDF defuddle reads comes through ladder(), whatever the link points to: the live
# link fetched like your browser, then like Chrome (Cloudflare checks a copied Safari harder), then
# like Chrome with your contact as the user agent (sites that want scripts to say who they are),
# then as Google's crawler, then the copy in Safari's cache (a page or image the user opened there;
# macOS), then from the archives. Images take the same ladder, with archived copies of the file only. Each answer is checked the same way
# (blocked()); what came back (a PDF, a page) decides what happens next, not the link's ending.
# A Got is one answer: {'status', 'url' (after redirects), 'headers' (lower-case names), 'body'
# (bytes), 'via' (the step), 'archive_url' (the snapshot, for archived copies)}.

CHROME = ('chrome', 'chrome', '')   # the newest Chrome profile


def _got(status, url, headers, body, archive_url=None):
    return {'status': status, 'url': url, 'headers': headers or {}, 'body': body or b'', 'via': '',
            'archive_url': archive_url}


def curl_get(url, headers=None, max_time=25):
    """url fetched by plain curl with these request headers, as a Got, or None."""
    with tempfile.TemporaryDirectory() as tmp:
        head, body = os.path.join(tmp, 'head'), os.path.join(tmp, 'body')
        try:
            out = curl(url, '-D', head, '-o', body, '-w', '%{http_code} %{url_effective}',
                       *[a for k, v in (headers or {}).items() for a in ('-H', f'{k}: {v}')],
                       max_time=max_time, text=True).stdout
            with open(head, encoding='latin-1') as f:
                block = re.split(r'\r?\n\r?\n(?=HTTP/)', f.read().strip())[-1]   # the last redirect's
            with open(body, 'rb') as f:
                data = f.read()
        except (OSError, subprocess.SubprocessError):
            return None
    status, _, final = out.partition(' ')
    fields = (line.partition(':') for line in block.splitlines()[1:])
    return _got(int(status) if status.isdigit() else 0, final or url,
                {k.strip().lower(): v.strip() for k, _, v in fields if v}, data)


def is_pdf(got):
    return b'%PDF-' in got['body'][:1024]


def got_text(got):
    """A Got's body as text, in the charset its headers or the page name (UTF-8 otherwise)."""
    m = re.search(r'charset=["\']?([\w-]+)', got['headers'].get('content-type', '')) or \
        re.search(r'charset=["\']?([\w-]+)', got['body'][:2000].decode('ascii', errors='replace'))
    try:
        return got['body'].decode(m.group(1) if m else 'utf-8', errors='replace')
    except LookupError:
        return got['body'].decode('utf-8', errors='replace')


def contact_agent():
    """'Name email' for sites that ask scripts to say who they are, or '' without an email."""
    return ' '.join(x for x in (CONTACT_NAME, CONTACT_EMAIL) if x) if CONTACT_EMAIL else ''


def _live(browser=None, agent='', headers=None):
    """A live step: a browser's fingerprint (None: yours), the bpc rule's headers, extra headers,
    and agent as the user agent when given; plain curl when uv is missing."""
    def get(url, max_time):
        extra = bpc_headers(bpc_rule(url)) | (headers or {}) | ({'User-Agent': agent} if agent else {})
        if shutil.which('uv'):
            return browser_fetch(url, extra, browser, max_time)
        return curl_get(url, {'User-Agent': BROWSER_UA} | extra, max_time)
    return get


def _snapshot(find, raw=True):
    """An archive step: find(url) gives the snapshot URL; raw: read its id_ form, the file as it
    was captured (a page's HTML without the archive's toolbar, or the PDF itself)."""
    def get(url, max_time):
        snapshot = find(url)
        if not snapshot:
            return None
        if not raw:
            got = curl_get(snapshot, max_time=max_time)
            return got and dict(got, url=snapshot, archive_url=snapshot)
        raw_url = re.sub(r'(/\d{14})[a-z_]*/', r'\1id_/', snapshot, count=1)
        if 'web.archive.org' not in snapshot:   # keeps the archive's status, so blocked() sees a 429
            got = curl_get(raw_url, max_time=max_time)
            return got and dict(got, url=snapshot, archive_url=snapshot)
        body = wayback_get(raw_url)
        return _got(200, snapshot, {}, body, archive_url=snapshot) if body else None
    return get


def _cached(url, max_time):
    """The cache step: the copy in Safari's cache of a link the user opened there."""
    body = browser_cache([url]).get(url)
    return _got(200, url, {}, body) if body else None


def _common_crawl(url, max_time):
    found = common_crawl_page(url)
    return _got(200, url, {'content-type': found[0]}, found[1]) if found else None


# The archives in the order tried: (step, get); the same step name may come twice (a snapshot,
# then a fresh capture)
ARCHIVE_STEPS = [
    ('wayback',      _snapshot(wayback_snapshot)),
    ('wayback',      _snapshot(wayback_save)),
    ('archive-is',   _snapshot(archive_is_snapshot, raw=False)),
    ('archive-is',   _snapshot(archive_is_save, raw=False)),
    ('arquivo',      _snapshot(arquivo_snapshot)),
    ('common-crawl', _common_crawl),
]
# Images: only copies of the file itself that already exist (archive.is keeps pages, not files, and a
# fresh capture per image would take minutes)
IMAGE_ARCHIVE_STEPS = [ARCHIVE_STEPS[0]] + [s for s in ARCHIVE_STEPS if s[0] in ('arquivo', 'common-crawl')]
STEPS = ['browser', 'chrome', 'contact', 'google', 'cache', 'wayback', 'archive-is', 'arquivo', 'common-crawl']


def ladder_steps(url, archives=True, headers=None):
    """The steps for url, in order: (name, get), where get(url, max_time) gives a Got or None.
    archives: True for ARCHIVE_STEPS, or a list of archive steps; headers: sent by the live steps."""
    steps = [('browser', _live(headers=headers))]
    if _browser()[1] != 'chrome' and shutil.which('uv'):
        steps.append(('chrome', _live(CHROME, headers=headers)))
    if contact_agent():
        steps.append(('contact', _live(CHROME, contact_agent(), headers)))
    steps.append(('google', lambda u, t: curl_get(u, (headers or {}) | {'User-Agent': GOOGLEBOT_UA}, t)))
    if sys.platform == 'darwin':   # what the user opened in Safari: refused live, but newer than an archive
        steps.append(('cache', _cached))
    if isinstance(archives, list):
        steps += archives
    elif archives:
        steps += ARCHIVE_STEPS
        if bpc_rule(url).get('archive_is'):   # sites whose bpc rule reads them from archive.is: right after your browser
            steps = steps[:1] + [s for s in ARCHIVE_STEPS if s[0] == 'archive-is'] + \
                    [s for s in steps[1:] if s[0] != 'archive-is']
    return steps


# Pages a site sends instead of the link: a browser check, or a refusal that names what it wants.
# (pattern in the page's HTML, why, whether a person can pass it in their browser). blocked() uses
# them for every answer, and Safari (_SAFARI_STATE_JS) to tell a check from a page; the patterns are
# also JavaScript regular expressions. Error pages: _ERROR_TITLE; short refusals: _BLOCKED_PAGE.
_BLOCK_PAGES = [
    (re.compile(rb'<title>\s*(?:Just a moment\.\.\.|Attention Required! \| Cloudflare)|window\._cf_chl_opt', re.I),
     "Cloudflare's browser check", True),
    (re.compile(rb'Undeclared Automated Tool', re.I),
     'the site wants scripts to say who they are (set CONTACT_NAME and CONTACT_EMAIL)', False),
    (re.compile(rb'<title>\s*DDoS-Guard', re.I), "DDoS-Guard's browser check", True),
    # The Wayback Machine's 429 page: its answer to curl's own user agent (curl/8.x), whatever the rate
    (re.compile(rb'flagged\s+it\s+as\s+suspected\s+abusive\s+bot\s+traffic', re.I),   # wayback_get keeps no status
     "the Wayback Machine's bot block", False),
    (re.compile(rb'<title>\s*(?:Checking your browser|Preparing to download \.\.\.)|namedItem\("solution"\)', re.I),
     'a browser check', True),
    (re.compile(rb'<title>\s*(?:Verify you are (?:a )?human|Are you a robot|Human verification|Security check|'
                rb'[^<]{0,40}captcha)|id="px-captcha"|captcha-delivery\.com', re.I),
     'a human check (captcha)', True),
]

_REFUSED = {}   # url → why each step failed ('chrome: Cloudflare's browser check'), for the report


def blocked(got):
    """Why this answer isn't the link (an HTTP error, a browser check or a block page), or None."""
    if got['headers'].get('cf-mitigated') == 'challenge':
        return "Cloudflare's browser check"
    if not is_pdf(got):
        for sign, why, _ in _BLOCK_PAGES:
            if sign.search(got['body'][:30000]):
                return why
    if got['status'] >= 400:
        return f'HTTP {got["status"]}'
    return None if got['body'].strip() else 'an empty answer'


# SAFARI_LOAD: Safari, driven by AppleScript (osascript -, then: mode, url, its site, more). Modes:
#   load <window> <referrer> <link as JSON>: a tab in defuddle's hidden window (made once per Safari
#     session; 0 = none yet) loads the link, coming from the referrer page when there is one (a bpc
#     rule's: Safari then sends it as a real visitor's browser would); a loaded page is scrolled to its end (lazy images load) and its images waited
#     for; the page is read as shown and the tab closes. Prints the window's id, the page's state,
#     its address and the page.
#   state: the state of the user's own tab on the link's site ('gone' without one)
#   read: that tab scrolled and read like a loaded one, then closed; close: that tab closed
# A page's state (_SAFARI_STATE_JS): 'loading', 'check' (one of _BLOCK_PAGES a person can pass) or
# 'loaded' (what it is, Python decides: blocked(), usable()). Loaded means complete; a page that is still
# loading something after 60 s (an ad, a tracker) but has its HTML (interactive) counts then too.
_SAFARI_STATE_JS = """(function () {
  if (!/^http/.test(location.protocol) || document.readyState == 'loading' ||
      (document.readyState != 'complete' && !window.defuddleLate)) return 'loading';
  var html = document.documentElement.outerHTML.slice(0, 30000);
  return CHECKS.some(function (c) { return new RegExp(c, 'i').test(html) }) ? 'check' : 'loaded';
})()""".replace('CHECKS', json.dumps([p.pattern.decode() for p, _, person in _BLOCK_PAGES if person]))
_SAFARI_SCRIPT = r"""
on pageState(t)
	tell application "Safari" to return do JavaScript "STATE_JS" in t
end pageState

-- The state once loaded: 'loaded' at once, 'check' when it stays one for 15 s (Cloudflare's
-- automatic check passes by itself in a few), 'loading' after 60 s (unless its HTML is there)
on waitState(t)
	set s to "loading"
	set checks to 0
	repeat 120 times
		try
			set s to pageState(t)
		end try
		if s is "loaded" then exit repeat
		if s is "check" then
			set checks to checks + 1
			if checks ≥ 30 then exit repeat
		end if
		delay 0.5
	end repeat
	if s is "loading" then
		try
			tell application "Safari" to do JavaScript "window.defuddleLate = true" in t
			set s to pageState(t)
		end try
	end if
	return s
end waitState

on readTab(t)
	tell application "Safari"
		repeat 100 times
			if (do JavaScript "window.scrollBy(0, innerHeight * 0.8); (scrollY + innerHeight + 2 >= document.documentElement.scrollHeight) + ''" in t) is "true" then exit repeat
			delay 0.4
		end repeat
		repeat 20 times
			delay 0.5
			if (do JavaScript "[].every.call(document.images, function (i) { return i.complete }) + ''" in t) is "true" then exit repeat
		end repeat
		return do JavaScript "document.documentElement.outerHTML" in t
	end tell
end readTab

-- The user's newest tab on the site, or missing value (a hidden window's tabs aren't listed)
on findTab(site)
	set found to missing value
	tell application "Safari"
		repeat with w in windows
			try
				repeat with t in tabs of w
					try
						if (URL of t) contains site then set found to contents of t
					end try
				end repeat
			end try
		end repeat
	end tell
	return found
end findTab

on run argv
	set {mode, u, site} to {item 1 of argv, item 2 of argv, item 3 of argv}
	if mode is "load" then
		set wid to (item 4 of argv) as integer
		tell application "Safari"
			if wid is 0 or not (exists window id wid) then
				set wid to 0
			else if visible of window id wid then
				set wid to 0
			end if
			if wid is 0 then
				make new document
				set wid to id of front window
				set visible of window id wid to false
			end if
			set refURL to item 5 of argv
			if refURL is "" then set refURL to u
			set t to make new tab at end of tabs of window id wid with properties {URL:refURL}
		end tell
		try
			if refURL is not u then
				waitState(t)
				tell application "Safari" to do JavaScript "location.href = " & (item 6 of argv) in t
				repeat 40 times
					delay 0.5
					try
						tell application "Safari" to set here to do JavaScript "location.hostname" in t
						if here contains site then exit repeat
					end try
				end repeat
			end if
			set s to waitState(t)
			if s is "loaded" then
				set page to readTab(t)
			else
				set page to ""
				try
					tell application "Safari" to set page to do JavaScript "document.documentElement.outerHTML" in t
				end try
			end if
			tell application "Safari"
				set here to URL of t
				close t
			end tell
		on error e
			tell application "Safari" to close t
			error e
		end try
		return (wid as text) & linefeed & s & linefeed & here & linefeed & page
	end if
	set t to findTab(site)
	if t is missing value then return "gone"
	if mode is "state" then
		try
			return pageState(t)
		on error
			return "loading"
		end try
	end if
	if mode is "read" then
		set page to readTab(t)
		tell application "Safari"
			set here to URL of t
			close t
		end tell
		return "loaded" & linefeed & here & linefeed & page
	end if
	tell application "Safari" to close t
	return "closed"
end run
""".replace('STATE_JS', _SAFARI_STATE_JS.replace('\\', '\\\\').replace('"', '\\"').replace('\n', ' '))
_SAFARI_WINDOW = os.path.join(tempfile.gettempdir(), 'defuddle-safari-window')   # its id, between runs
_SAFARI_LOADED = set()
_SAFARI_PAGES = {}   # url → what the hidden window got for it ({'state', 'url', 'html'})


def _safari(mode, url, *more, timeout=60):
    """Run _SAFARI_SCRIPT in mode on url: its output, or None (printing why) when it fails."""
    site = urlparse(url).netloc.lower().removeprefix('www.')
    try:
        r = subprocess.run(['osascript', '-', mode, url, site, *more], input=_SAFARI_SCRIPT,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        print('Safari did not finish in time.', file=sys.stderr)
        return None
    if r.returncode:
        why = r.stderr.strip().split('error: ', 1)[-1]
        print(f'Safari could not load it: {why}' + ('\nTurn on Safari > Develop > Allow JavaScript from '
              'Apple Events, or set SAFARI_LOAD = False.' if 'JavaScript' in why else ''), file=sys.stderr)
        return None
    return r.stdout.removesuffix('\n')


def _safari_page(out, state=None):
    """{'state', 'url', 'html'} from a load's or read's output (lines: state, address, page)."""
    s, here, page = (out.split('\n', 2) + ['', ''])[:3]
    return {'state': state or s, 'url': here or '', 'html': page}


def safari_load(url, again=False):
    """SAFARI_LOAD (macOS): load url in a hidden Safari window (see _SAFARI_SCRIPT), once per run
    (again: once more), so that Safari's cache has it and its images. One load at a time (a batch's
    links wait their turn). {'state', 'url', 'html'} (html: the page as shown, for 'ok'), or None."""
    if not (SAFARI_LOAD and sys.platform == 'darwin') or (url in _SAFARI_LOADED and not again):
        return None
    _SAFARI_LOADED.add(url)
    import fcntl
    referrer = bpc_headers(bpc_rule(url)).get('Referer', '')
    print('Loading it in a hidden Safari window' + (f', coming from {urlparse(referrer).netloc}' if referrer else '')
          + '...', file=sys.stderr, flush=True)
    with open(_SAFARI_WINDOW, 'a+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        out = _safari('load', url, f.read().strip() or '0', referrer, json.dumps(url), timeout=180)
        if out is None:
            return None
        window, _, out = out.partition('\n')
        f.seek(0)
        f.truncate()
        f.write(window)
    page = _SAFARI_PAGES[url] = _safari_page(out)
    return page


def safari_problem(url):
    """Why the page the hidden window got for url isn't the content, for the report: one of
    _BLOCK_PAGES, else its title (e.g. "403 Forbidden"), else 'an empty page'."""
    page = _SAFARI_PAGES.get(url) or {}
    shown = page.get('html') or ''
    title = re.search(r'<title[^>]*>\s*([^<]{1,100}?)\s*</title>', shown, re.I)
    return blocked(_got(200, url, {}, shown.encode())) or (f'"{html.unescape(title.group(1))}"' if title else
                                                         'an empty page')


def safari_check(url):
    """The hidden window showed a human check: open url in a Safari tab for the user and wait
    (BROWSER_WAIT s, 0: no limit) until they pass it, then read it: in the hidden window again
    (the pass is a cookie it shares) and close their tab, else from their tab. The page
    ({'state', 'url', 'html'}), or None when they close the tab or the time is up."""
    print('Safari shows a human check (a captcha, a login): opened it in Safari for you. Pass it and defuddle '
          'goes on by itself; closing the tab skips it.', file=sys.stderr, flush=True)
    _release_slot()   # no converting while waiting for the user
    subprocess.run(['open', '-a', 'Safari', url], capture_output=True)
    start, seen = time.time(), False
    while not BROWSER_WAIT or time.time() < start + BROWSER_WAIT:
        time.sleep(2)
        state = _safari('state', url, timeout=30)
        if state == 'gone':
            if seen or time.time() > start + 30:
                print('Its tab was closed: going on without it.', file=sys.stderr, flush=True)
                return None
            continue
        seen = seen or state is not None
        if state == 'loaded':
            print('Passed: reading it...', file=sys.stderr, flush=True)
            page = safari_load(url, again=True)
            if page and page['state'] != 'check':
                _safari('close', url)
                return page
            out = _safari('read', url, timeout=120)
            return _safari_page(out) if out else None
    print('The human check was not passed in time: going on without it.', file=sys.stderr, flush=True)
    return None


def cache_wait(urls, wait=15, settle=3):
    """{url: bytes} of the urls in Safari's cache, waiting while Safari still writes them after a
    load: until all are there, none came in for settle s (a site may forbid caching), or wait s."""
    found, start = {}, time.time()
    last = start
    while True:
        now = browser_cache(urls)
        if len(now) > len(found):
            found, last = now, time.time()
        if len(found) == len(urls) or time.time() - last >= settle or time.time() - start >= wait:
            return found
        time.sleep(0.5)


def ladder(url, take, archives=True, max_time=25, only=None, headers=None, quiet=False, load=False):
    """Each step in turn (only: just the steps named) until take(got) returns a result, which is
    returned; take returns None to go on. Answers that blocked() refuses never reach take; the
    reasons are kept in _REFUSED[url] (and printed unless quiet). archives and headers: see
    ladder_steps. load: when no step gave a result, load the link in a hidden Safari window
    (SAFARI_LOAD) and try the cache step once more. Returns None when no step gave a result."""
    refused = _REFUSED.setdefault(url, [])

    def attempt(name, get):
        try:
            got = get(url, max_time)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            got = None
        if not got:
            return None
        got['via'], got['get'] = name, get
        if why := blocked(got):
            if not quiet:
                print(f'{name}: {why}', file=sys.stderr, flush=True)
            refused.append(f'{name}: {why}')
            return None
        return take(got)

    for name, get in ladder_steps(url, archives, headers):
        if not (only and name not in only) and (result := attempt(name, get)) is not None:
            return result
    if load and (not only or 'cache' in only) and not page_gone(url) and (page := safari_load(url)):
        if page['state'] == 'check':
            page = safari_check(url)
        if page:   # Safari's cache has the file as sent (a PDF), else the page as shown
            if cache_wait([url]) and (result := attempt('cache', _cached)) is not None:
                return result
            if page['state'] == 'loaded':
                return attempt('safari', lambda u, t: _got(200, page['url'] or url, {'content-type': 'text/html; charset=utf-8'},
                                                           page['html'].encode()))
    return None


def open_for_user(url):
    """The last step, when no step gets the link: open it in the user's browser and wait (BROWSER_WAIT)
    until they let it load there or save it, then go on with that (wait_in_browser). Returns when
    they close its tab or the time is up. In a run that already waited (DEFUDDLE_RERUN): only says so."""
    if os.environ.get('DEFUDDLE_RERUN'):
        print('What the browser gave can\'t be read either.', file=sys.stderr)
        return
    if page_gone(url):
        print('The page doesn\'t exist (HTTP 404 on every step): not opening it in your browser.', file=sys.stderr)
        return
    if page := _SAFARI_PAGES.get(url):   # Safari had it: the user's browser wouldn't show more
        if page['state'] != 'check':   # (a check the user didn't pass has said so already)
            print(f'Safari couldn\'t load it either ({safari_problem(url)}): not opening it in your browser.',
                  file=sys.stderr)
        return
    import webbrowser
    before = _site_tabs(url)   # the user's own tabs on its site, already open
    try:
        webbrowser.open(url)
    except Exception:
        pass
    home, folder = os.path.expanduser('~'), downloads_dir()
    shown = '~' + folder[len(home):] if folder.startswith(home + os.sep) else folder
    limit = f'up to {BROWSER_WAIT // 60} min' if BROWSER_WAIT >= 120 else \
        f'up to {BROWSER_WAIT} s' if BROWSER_WAIT else 'with no time limit'
    print(f'Opened in your browser: {url}\n'
          + ('A hidden Safari window didn\'t get it either. Save it there: ' if url in _SAFARI_LOADED else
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
    app = _BROWSER_APPS.get(_default_browser()[0]) if sys.platform == 'darwin' else None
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
    return None if tabs is None else sum(_cache_key(t)[0] == _cache_key(url)[0] for t in tabs)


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
        if not name.lower().endswith(_SAVED_PAGE + ('.pdf',)) or \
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
            sources = _where_from(path) if name.lower().endswith('.pdf') else [read_saved_page(path)[1]]
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        sources = [s for s in sources if s]
        if not sources or any(_cache_key(s)[0] == _cache_key(url)[0] for s in sources):
            return path
    return None


def wait_in_browser(url, folder, before):
    """After the link opened in the user's browser: every 2 s, look for a new copy of it in Safari's
    cache (they let it load) and in folder (they saved it), and run defuddle again on it in this
    process: on the link (the cache step reads it) or on the saved file with --source. Returns when
    its tab is closed (the tabs on the link's site, more than `before` once it opened, are back to
    `before`), or after BROWSER_WAIT s (0: no limit)."""
    _release_slot()   # no converting while waiting for the user
    start, sizes, seen = time.time(), {}, False
    old = (_cached(url, 0) or {}).get('body')   # a copy the steps already found unusable

    def found():
        got = _cached(url, 0)
        if got and got['body'] != old and not blocked(got):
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
    os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)] + argv)


_RAW_URL = None   # the link as given (main), replaced by _rerun


def page_gone(url):
    """Every live step that answered said 404 or 410: the page doesn't exist (an archive may still
    have had it; those were tried before this is asked)."""
    live = [r for r in _REFUSED.get(url) or [] if r.split(':')[0] in ('browser', 'chrome', 'contact', 'google')]
    return bool(live) and all(r.endswith(('HTTP 404', 'HTTP 410')) for r in live)


def refused_message(url):
    """What blocked url at each step, as lines for the report, or ''."""
    seen = list(dict.fromkeys(_REFUSED.get(url) or []))
    return ('Refused: ' + '; '.join(seen) + '.\n') if seen else ''


_FETCHED_PDF = {}   # url → its Got, when the PDF came with the link's first fetch


def fetch_pdf(url, path, max_time=60, archives=False, load=False):
    """Download the PDF at url to path through the ladder (archives: also from the archives; load:
    also from a hidden Safari window, see ladder). Returns (content type, file name the server gives it): the Content-Disposition name, else
    the last part of the final URL when it ends in .pdf; ('', '') when no step gave a PDF."""
    got = _FETCHED_PDF.pop(url, None) or ladder(url, lambda g: g if is_pdf(g) else None, archives, max_time,
                                                 load=load)
    if not got:
        return '', ''
    with open(path, 'wb') as f:
        f.write(got['body'])
    names = re.findall(r'\bfilename\*?=(?:[\w-]+\'[\w-]*\')?"?([^";\r\n]+)', got['headers'].get('content-disposition', ''))
    base = unquote(urlparse(got['url']).path.rsplit('/', 1)[-1])
    return 'application/pdf', unquote(names[-1]).strip() if names else base if base.lower().endswith('.pdf') else ''


def fetch_page(url, max_time=25):
    """(HTML, final URL) of the live page at url by the first step that isn't refused, or ('', url)."""
    got = ladder(url, lambda g: g if not is_pdf(g) else None, archives=False, max_time=max_time)
    return (got_text(got), got['url']) if got else ('', url)


def fetch_for_method(url, method):
    """Fetch using one step of the ladder. Returns (d, used_method); d is {'pdf': True} when it
    gave a PDF. 'native', 'native-md' and 'native-page' are the browser step."""
    method = 'browser' if method.startswith('native') else method
    if method not in STEPS:
        return {}, method
    d, used, _ = fetch_article(url, only={method})
    if not d and method in ('wayback', 'archive-is', 'arquivo', 'common-crawl'):
        print({'wayback': 'No Wayback Machine snapshot found for this URL'
                          + ('' if INTERNET_ARCHIVE_API_KEY else ' (Save Page Now needs Internet Archive keys)') + '.',
               'common-crawl': 'Not in the newest Common Crawl crawls.',
               'archive-is': 'archive.is requires a captcha for this URL.\n'
                             'Please visit this URL, save the page, and solve the captcha:\n'
                             f'https://archive.is/?url={quote(url, safe=":/?")}',
               'arquivo': 'No Arquivo.pt snapshot found for this URL.'}[method], file=sys.stderr)
    return d, used or method


# Scans above 160 dpi go to 150 dpi at JPEG quality 75, fonts are trimmed to the characters used.
# Forms and protected files are left alone; the result is only used if pages and text are unchanged.
_FIGURES = r'''
import io, json, os, subprocess, sys
import numpy as np
from PIL import Image

def invert_kind(path):
    """'ink': black or grey ink on white or transparent, which #invert shows well in dark mode;
    'colour': a flat-colour chart or diagram on white or transparent; None: anything else (photos,
    screenshots, dark images). The image at most 400 px, SVGs drawn by resvg."""
    if path.lower().endswith('.svg'):
        import resvg_py
        im = Image.open(io.BytesIO(bytes(resvg_py.svg_to_bytes(svg_path=path, width=400))))
    else:
        im = Image.open(path)
    im = im.convert('RGBA')
    im.thumbnail((400, 400))
    a = np.asarray(im, dtype=np.int32)
    h, w = a.shape[:2]
    if h < 8 or w < 8:
        return None
    rgb, alpha = a[..., :3], a[..., 3]
    background = (alpha < 32) | (rgb.min(axis=2) > 230)            # transparent or white
    ring = max(1, round(min(h, w) * 0.03))
    edge = np.ones((h, w), bool); edge[ring:-ring, ring:-ring] = False
    if background[edge].mean() < 0.75 or background.mean() < 0.5:   # 0.75: a diagram may touch its edges
        return None                                                  # no white or clear margin and background
    ink = rgb[~background]
    if not len(ink):
        return None
    counts = np.sort(np.bincount(((ink >> 4) @ np.array([256, 16, 1])).ravel()))[::-1]
    if np.searchsorted(np.cumsum(counts), 0.95 * len(ink)) + 1 > 48:
        return None                                                  # more than 48 flat colours: shading
    return 'ink' if ((ink.max(axis=1) - ink.min(axis=1)) > 60).mean() <= 0.15 else 'colour'

def box(a, r=3):
    p = np.pad(a, r + 1, mode='edge').cumsum(0).cumsum(1); k = 2 * r + 1
    s = p[k:, k:] - p[:-k, k:] - p[k:, :-k] + p[:-k, :-k]
    return s[:a.shape[0], :a.shape[1]] / (k * k)

gray_on, color_on, invert_on, invert_colour = (a == '1' for a in sys.argv[1:5])
out, inverted = {}, []
for path in sys.argv[5:]:
    if not (gray_on or color_on) or path.lower().endswith('.svg'):
        continue
    try:
        im = Image.open(path)
        if im.mode in ('RGBA', 'LA', 'P') and 'transparency' in im.info or im.mode in ('RGBA', 'LA'):
            continue                                        # keep transparency as it is
        rgb = np.asarray(im.convert('RGB'), dtype=np.float64)
        colour = np.percentile(np.ptp(rgb, axis=2), 99) > 24
        if not (color_on if colour else gray_on):
            continue
        g = rgb.mean(axis=2)
        mean = box(g); std = np.sqrt(np.maximum(box(g * g) - mean ** 2, 0))
        smooth = (g > 40) & (g < 215) & (std < 6)            # grey areas without edges: where bands would show
        tmp = os.path.splitext(path)[0] + '.fig.png'
        if colour:
            # a chart or diagram has a background: one colour (16 levels per channel) covers most of it
            keys = (rgb.astype(np.int32) >> 4) @ np.array([256, 16, 1])
            if np.bincount(keys.ravel()).max() / keys.size < 0.65:
                continue                                    # a photo
            # JPEG noise to pure white / black, so the palette isn't spent on it
            clean = np.where((rgb.min(axis=2) > 225)[..., None], 255, np.where((rgb.max(axis=2) < 30)[..., None], 0, rgb))
            Image.fromarray(clean.astype(np.uint8), 'RGB').save(tmp)
            for levels in (16, 64):
                if subprocess.run(['pngquant', '--force', '--nofs', '--speed', '1', '--output', tmp, str(levels), tmp],
                                  capture_output=True).returncode != 0:
                    break
                q = np.asarray(Image.open(tmp).convert('RGB'), dtype=np.float64)
                err = np.sqrt(((q - clean) ** 2).sum(axis=2))
                band = float(err[smooth].mean()) if smooth.sum() > 500 else 0.0
                if smooth.mean() <= 0.03 or band <= (6.0 if levels == 16 else 12.0):
                    break
                Image.fromarray(clean.astype(np.uint8), 'RGB').save(tmp)
            else:
                os.remove(tmp); continue                    # bands even with 64 colours: shading, not flat colour
        else:
            clean = np.where(g > 225, 255, np.where(g < 30, 0, g))   # scan noise to pure white / black
            if ((g > 40) & (g < 215)).mean() > 0.6 and smooth.mean() < 0.1:
                continue                                    # mostly textured grey: a photo, not a figure
            base = Image.fromarray(clean.astype(np.uint8), 'L')
            for levels in (8, 32):
                q = base.quantize(colors=levels, dither=Image.Dither.NONE)
                band = float(np.abs(np.asarray(q.convert('L'), dtype=np.float64) - mean)[smooth].mean()) if smooth.sum() > 500 else 0.0
                if smooth.mean() <= 0.03 or band <= 3.0:
                    q.save(tmp, optimize=True)
                    subprocess.run(['pngquant', '--force', '--skip-if-larger', '--speed', '1', '--quality', '90-100',
                                    '--ext', '.png', tmp], capture_output=True)
                    break
            else:
                continue                                    # a photo: bands even with 32 greys
        if not os.path.exists(tmp):
            continue
        if os.path.getsize(tmp) > 2 * os.path.getsize(path):
            os.remove(tmp); continue
        final = os.path.splitext(path)[0] + '.png'
        os.replace(tmp, final)
        if final != path:
            os.remove(path)
        out[path] = final
    except Exception:
        continue
# Judged on the final image: a download's antialiasing or JPEG noise can look like shading, until
# the figure is reduced to its few greys or colours
for path in (out.get(p, p) for p in sys.argv[5:]) if invert_on else ():
    try:
        kind = invert_kind(path)
        if kind == 'ink' or kind == 'colour' and invert_colour:
            inverted.append(path)
    except Exception:
        pass
print(json.dumps({'changed': out, 'invert': inverted}))
'''

def optimize_figures(paths, gray=True, color=True, invert=False, invert_colour=False):
    """Figures as small palette PNGs: grey images (scanned graphs, line art) with 8 grey levels, or 32
    when 8 would show bands in smooth shading; colour charts and diagrams (one colour, the background,
    covers at least 65% of the image) with 16 colours, or 64. Photos and transparent images are left
    alone, and so is an image whose PNG would be more than twice its size. With invert, also which
    images show well with Obsidian's #invert in dark mode: black ink on white or transparent (at least
    75% of the border and half the image white or clear, at most 15% coloured ink, at most 48 flat
    colours), and with invert_colour flat-colour charts too. One uv run for all paths (Pillow + numpy,
    resvg for SVGs, in isolation). Returns ({old path: new path} for the images that changed, [the
    final paths to invert])."""
    if not paths or not (gray or color or invert) or not shutil.which('uv'):
        return {}, []
    svg = ['--with', 'resvg-py'] if invert and any(p.lower().endswith('.svg') for p in paths) else []
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pillow', '--with', 'numpy', *svg,
                            'python', '-c', _FIGURES, *(str(int(f)) for f in (gray, color, invert, invert_colour)),
                            *paths], capture_output=True, text=True, timeout=600)
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        return out.get('changed', {}), out.get('invert', [])
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}, []

_PDF_OCR = '''
import sys, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
src, out, tessdata = sys.argv[1:4]
doc = pymupdf.open(src)
font = pymupdf.Font('helv')
done = 0
for page in doc:
    if len(page.get_text('words')) >= 50:       # the page already has a text layer
        continue
    tp = page.get_textpage_ocr(language='eng', dpi=300, full=True, tessdata=tessdata)
    words = page.get_text('words', textpage=tp)
    if not words:
        continue
    tw = pymupdf.TextWriter(page.rect)          # all of a page's text in one go keeps the file small
    for x0, y0, x1, y1, word, *_ in words:
        w = font.text_length(word, fontsize=1)
        size = min((x1 - x0) / w if w else y1 - y0, (y1 - y0) * 1.1)
        tw.append((x0, y1 - (y1 - y0) * 0.2), word, font=font, fontsize=size)
    tw.write_text(page, render_mode=3)          # invisible: searchable and selectable only
    done += 1
if done:
    doc.save(out, garbage=4, deflate=True, clean=True)
print(done)
'''

def _tessdata_dir():
    """Folder with Tesseract's language data (TESSDATA_PREFIX, else what tesseract reports), or None."""
    if os.environ.get('TESSDATA_PREFIX'):
        return os.environ['TESSDATA_PREFIX']
    try:
        out = subprocess.run(['tesseract', '--list-langs'], capture_output=True, text=True, timeout=20)
        m = re.search(r'"([^"]+)"', out.stdout + out.stderr)
        return m.group(1) if m else None
    except (OSError, subprocess.SubprocessError):
        return None

_PDF_PREPARE = '''
import sys, json, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
src, out = sys.argv[1:3]
doc = pymupdf.open(src)                          # opening repairs a damaged cross-reference table
if doc.needs_pass:
    doc.authenticate('')                         # "encrypted" with an empty password
changed = doc.is_repaired or doc.is_encrypted
if len(sys.argv) > 3:                            # --pages: only these pages (1-based, inclusive)
    first, last = map(int, sys.argv[3].split('-'))
    doc.select(list(range(max(first, 1) - 1, min(last, doc.page_count))))
    changed = True
flattened = []
for page in doc:
    r = page.rect
    mx, my = r.width / 2, r.height / 2         # sticking out by more than half the page: not a normal crop
    boxes = [i['bbox'] for i in page.get_image_info()] + [d['rect'] for d in page.get_drawings()]
    if any(b[2] - b[0] > 1 and b[3] - b[1] > 1
           and (b[0] < r.x0 - mx or b[1] < r.y0 - my or b[2] > r.x1 + mx or b[3] > r.y1 + my) for b in boxes):
        # Graphics far outside the page (e.g. a cover cut from a two-page spread) can make marker lose
        # every following page. Keep the text as it is and replace the graphics by an image of their
        # visible part: render them from a copy without text, then remove them from the page.
        # Unrotated while doing so, so the image goes back the way it was rendered
        rotation = page.rotation
        page.set_rotation(0)
        r = page.rect
        tmp = pymupdf.open()
        tmp.insert_pdf(doc, from_page=page.number, to_page=page.number)
        tmp[0].add_redact_annot(tmp[0].rect)
        tmp[0].apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                                text=pymupdf.PDF_REDACT_TEXT_REMOVE)
        pix = tmp[0].get_pixmap(dpi=200)
        page.add_redact_annot(r)
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_REMOVE,
                              graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_TOUCHED, text=pymupdf.PDF_REDACT_TEXT_NONE)
        page.insert_image(r, pixmap=pix, overlay=False)
        page.set_rotation(rotation)
        flattened.append(page.number + 1)
if changed or flattened:
    doc.save(out, garbage=3, deflate=True)
print(json.dumps({'repaired': bool(doc.is_repaired), 'flattened': sorted(flattened), 'saved': bool(changed or flattened)}))
'''


def _prepare_pdf(path, out, pages=None):
    """Write a copy of the PDF that converts reliably to out, and return its path; the original is
    returned when nothing needs fixing (or uv is missing). Repairs damaged files, opens PDFs locked with
    an empty password, and trims graphics far outside the page to their visible part (text untouched)."""
    if not shutil.which('uv'):
        return path
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c',
                            _PDF_PREPARE, path, out] + ([pages] if pages else []),
                           capture_output=True, text=True, timeout=600)
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return path
    if info.get('repaired'):
        print('Repaired the PDF\'s file structure before converting', file=sys.stderr)
    if info.get('flattened'):
        pages = info['flattened']
        print(f'Page{"s" if len(pages) > 1 else ""} {", ".join(map(str, pages))} {"have" if len(pages) > 1 else "has"} '
              'graphics far outside the page: trimmed them to the visible part', file=sys.stderr)
    return out if info.get('saved') and os.path.exists(out) else path


def _ocr_pdf(path):
    """Add an invisible OCR text layer to the pages of a PDF that have no text (scans), in place.
    The scan images are left untouched, so the file only grows by the text (a few KB per page)."""
    words = _pdf_text_words(path) or 0
    try:
        m = re.search(r'^Pages:\s+(\d+)', subprocess.run(['pdfinfo', path], capture_output=True,
                                                         text=True).stdout, re.M)
        pages = int(m.group(1)) if m else 0
    except Exception:
        pages = 0
    if pages and words / pages >= 50:
        return                                          # has a text layer already
    if not shutil.which('tesseract') or not shutil.which('uv'):
        print('The PDF has no text layer; install tesseract (and uv) to add one with OCR_PDF.', file=sys.stderr)
        return
    tessdata = _tessdata_dir()
    if not tessdata:
        return
    print('Adding an OCR text layer to the PDF...', file=sys.stderr, flush=True)
    out = path + '.ocr.pdf'
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c', _PDF_OCR,
                            path, out, tessdata], capture_output=True, text=True, timeout=3600)
        done = int((r.stdout.strip().splitlines() or ['0'])[-1])
        if done and os.path.exists(out):
            os.replace(out, path)
            print(f'Added an OCR text layer to {done} page{"s" if done != 1 else ""}', file=sys.stderr)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    finally:
        if os.path.exists(out):
            os.remove(out)

_PDF_COMPRESS = '''
import sys, pymupdf
src, out = sys.argv[1:3]
pymupdf.TOOLS.mupdf_display_errors(False)
doc = pymupdf.open(src)
if doc.needs_pass or doc.is_encrypted or doc.is_form_pdf:
    sys.exit(3)
doc.rewrite_images(dpi_threshold=160, dpi_target=150, quality=75)
doc.subset_fonts()
doc.save(out, garbage=4, deflate=True)
a, b = pymupdf.open(src), pymupdf.open(out)
if len(a) != len(b) or any(x.get_text() != y.get_text() for x, y in zip(a, b)):
    sys.exit(4)
'''


def _compress_pdf(path):
    """Compress a saved PDF in place with PyMuPDF, run through uv so nothing has to be installed.
    Skips silently without uv, and keeps the original if the result isn't smaller."""
    if not shutil.which('uv'):
        return
    path = os.path.abspath(path)
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, 'compressed.pdf')
        try:
            r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c', _PDF_COMPRESS, path, out],
                               capture_output=True, cwd=tmp, timeout=600)
        except Exception:
            return
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) < os.path.getsize(path):
            before, after = os.path.getsize(path), os.path.getsize(out)
            shutil.move(out, path)
            print(f'Compressed the PDF: {before / 1e6:.1f} → {after / 1e6:.1f} MB')


def original_pdf_bytes(source=None, meta=None):
    """The original PDF's bytes: from source (URL or local path), else the PDF build_paper found (meta)."""
    meta = meta or {}
    data = None if source else meta.get('pdf')
    source = source or meta.get('pdf_url')
    if data is None and source and os.path.isfile(source):
        with open(source, 'rb') as f:
            data = f.read()
    elif data is None and source:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'original.pdf')
            try:
                fetch_pdf(source, path, 120)
                with open(path, 'rb') as f:
                    data = f.read()
            except Exception:
                data = None
    return data if data and b'%PDF' in data[:1024] else None


def save_original_pdf(save_dir, filename, source=None, meta=None):
    """--keep-pdf: save the original PDF next to the note as {filename}.pdf.
    source is the PDF's URL or local path; without one, the PDF build_paper found (meta) is used."""
    data = original_pdf_bytes(source, meta)
    if not data:
        print('WARNING: the original PDF could not be saved — the note was saved without it.', file=sys.stderr)
        return
    pdf_path = os.path.join(save_dir, f'{filename}.pdf')
    with open(pdf_path, 'wb') as f:
        f.write(data)
    print(f'Saved the original PDF as {filename}.pdf next to the note')
    if OCR_PDF:
        _ocr_pdf(pdf_path)
    if ENABLE_PDF_COMPRESSION:
        _compress_pdf(pdf_path)


METHODS = tuple(STEPS) + ('native', 'native-md', 'native-page')   # the ladder's steps; native* = browser (older name)
# Options that can differ per link: (option, args attribute, allowed values or None)
PER_LINK = (('--filename', 'filename', None), ('--method', 'method', METHODS), ('--doi', 'doi', None),
            ('--pages', 'pages', None), ('--as', 'as_type', ('doc', 'paper', 'book')), ('--source', 'source', None))


_SLOT = None   # this process's processing slot: an open file it holds a lock on


def _processing_slot():
    """Wait for one of the PARALLEL_JOBS processing slots before the heavy work, then for enough
    free memory (MIN_FREE_MEMORY). The slots are shared by every defuddle run on this computer, so
    batches started one after another, and single links, still convert PARALLEL_JOBS at a time.
    Links in a batch all start at once to fetch their paper or page (browser tabs open at the start)
    and only then take a slot. Without fcntl (Windows) only the memory check applies."""
    global _SLOT
    if _SLOT:
        return
    try:
        import fcntl
        folder = os.path.join(os.path.expanduser('~/.cache/defuddle'), 'slots')
        os.makedirs(folder, exist_ok=True)
    except (ImportError, OSError):
        folder = None
    told = False
    while folder and not _SLOT:
        for i in range(max(1, PARALLEL_JOBS)):
            f = open(os.path.join(folder, f'slot-{i}'), 'w')
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                _SLOT = f   # held until this process ends or _release_slot
                break
            except BlockingIOError:
                f.close()
        else:
            if not told:
                print('Waiting for a free processing slot (other defuddle runs are converting)...',
                      file=sys.stderr, flush=True)
                told = True
            time.sleep(2)
    _wait_for_memory()


def _release_slot():
    """Give this process's processing slot back (e.g. while it waits for a browser download)."""
    global _SLOT
    if _SLOT:
        _SLOT.close()   # closing the file drops its lock
        _SLOT = None


def _free_memory_percent():
    """Share of the computer's memory that is free for new work, in %, or None when unknown."""
    try:
        if sys.platform == 'darwin':   # the figure macOS's memory pressure is based on
            out = subprocess.run(['sysctl', '-n', 'kern.memorystatus_level'], capture_output=True,
                                 text=True, timeout=5).stdout
            return int(out.strip())
        with open('/proc/meminfo') as f:
            info = {k: int(v.split()[0]) for k, v in (line.split(':', 1) for line in f)}
        return 100 * info['MemAvailable'] // info['MemTotal']
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
        return None


def _wait_for_memory(what='conversion'):
    """Wait until MIN_FREE_MEMORY % of memory is free, so heavy work doesn't push the computer into
    swap. Says so once, and every 5 minutes while it keeps waiting."""
    if not MIN_FREE_MEMORY:
        return
    start, said = time.time(), None
    while (free := _free_memory_percent()) is not None and free < MIN_FREE_MEMORY:
        minutes = int((time.time() - start) // 300) * 5
        if said != minutes:
            print(f'Waiting for free memory before the {what}: {free}% free, {MIN_FREE_MEMORY}% needed'
                  + (f' ({minutes} min so far)' if minutes else '') + '...', file=sys.stderr, flush=True)
            said = minutes
        time.sleep(10)


def run_batch(urls, argv, per_link=None):
    """Process several links, each in its own defuddle process: up to FETCH_JOBS start at once and
    fetch their paper or page (so browser tabs for PDFs to save open at the start), and the
    converting runs PARALLEL_JOBS at a time over all defuddle runs (_processing_slot).
    per_link: {option: values} for the PER_LINK options, one value for every link or one per link.
    Progress lines are prefixed with the link's number; each link's output follows when it is done."""
    per_link = per_link or {}
    own_opts = ('--url',) + tuple(opt for opt, _, _ in PER_LINK)
    rest, skip = [], False
    for a in argv:
        if skip:
            skip = False
        elif a in own_opts:
            skip = True
        elif not a.startswith(tuple(o + '=' for o in own_opts)) and doi_link(a) not in urls:
            rest.append(a)   # (a plain DOI is in urls as its doi.org link)
    print(f'Processing {len(urls)} links: fetching all at once, converting {PARALLEL_JOBS} at a time...',
          file=sys.stderr, flush=True)
    env = {**os.environ, 'DEFUDDLE_BATCH_START': str(time.time()), 'DEFUDDLE_BATCH_CHILD': '1'}

    opened, lock = [], threading.Lock()   # DOIs whose page a link opened in the browser
    def one(n, url):
        with tempfile.TemporaryFile('w+', encoding='utf-8') as out:
            own = [x for opt, vals in per_link.items() if vals and (v := vals[n - 1 if len(vals) > 1 else 0])
                   for x in (opt, v)]
            p = subprocess.Popen([sys.executable, os.path.abspath(__file__), url] + rest + own,
                                 stdout=out, stderr=subprocess.PIPE, text=True, env=env)
            assert p.stderr   # set by stderr=PIPE
            for line in p.stderr:
                print(f'[{n}] {line}', end='', file=sys.stderr, flush=True)
                if m := re.match(r'Browser opened for DOI (\S+)', line):
                    with lock:   # one line with every page opened so far, for whoever relays it
                        opened.append(m.group(1))
                        k = len(opened)
                        print(f'Browser: {k} page{"s" if k > 1 else ""} opened, for DOI{"s" if k > 1 else ""} '
                              f'{", ".join(opened)} — save the PDF{"s" if k > 1 else ""} to your Downloads folder.',
                              file=sys.stderr, flush=True)
            p.wait()
            out.seek(0)
            return p.returncode, out.read()

    with ThreadPoolExecutor(max(1, FETCH_JOBS, PARALLEL_JOBS)) as ex:
        futures = [ex.submit(one, n, u) for n, u in enumerate(urls, 1)]
        codes = []
        for n, (url, fut) in enumerate(zip(urls, futures), 1):
            code, out = fut.result()
            codes.append(code)
            print(f'\n=== [{n}] {url}{"" if code == 0 else f" (failed, exit {code})"} ===')
            print(out.strip())
    return 0 if all(c == 0 for c in codes) else 1


# ── Books ─────────────────────────────────────────────────────────────────────
# A book converts like a long paper, but its structure needs more: parts and chapters (from the PDF's
# bookmarks), sections with their pages (from the printed table of contents), code listings and
# exercises that marker turns into headings, and the printed contents itself, which becomes tables.

_BOOK_OUTLINE = '''
import sys, json, pymupdf
pymupdf.TOOLS.mupdf_display_errors(False)
doc = pymupdf.open(sys.argv[1])
print(json.dumps({'pages': doc.page_count, 'outline': [[l, t, p] for l, t, p in doc.get_toc()]}))
'''


def _book_norm(text):
    """Comparable form of a heading or contents title: no markup, case or punctuation."""
    text = re.sub(r'\$[^$]*\$|<[^>]+>|[*_`]', ' ', text)
    return re.sub(r'[^a-z0-9]+', ' ', unicodedata.normalize('NFKD', text).lower()).strip()


def book_structure(pdf_path):
    """The book's structure: {'pages', 'outline': [(level, title, pdf page)], 'contents': [entries]}, each
    entry {'kind': part/chapter/section/item, 'num', 'title', 'page'} from the printed table of contents.
    None when the PDF can't be read."""
    if not shutil.which('uv'):
        return None
    try:
        r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'pymupdf', 'python', '-c',
                            _BOOK_OUTLINE, pdf_path], capture_output=True, text=True, timeout=300)
        info = json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None
    outline = [tuple(e) for e in info['outline']]
    # The printed contents: the pages of its bookmark, else the first pages that read like one
    first = next((i for i, (_, t, _) in enumerate(outline) if _book_norm(t) in ('contents', 'table of contents')), None)
    if first is not None:
        start = outline[first][2]
        end = next((p for _, _, p in outline[first + 1:] if p > start), start + 1) - 1
    else:
        # No bookmark: the page headed (Table of) Contents and the pages after it that are mostly entries
        start = end = None
        for n in range(1, min(40, info['pages']) + 1):
            page = subprocess.run(['pdftotext', '-f', str(n), '-l', str(n), '-layout', pdf_path, '-'],
                                  capture_output=True, text=True, timeout=60).stdout
            entries = len(re.findall(r'\S\s*\d+\s*$', page, re.M))
            if start is None and re.search(r'(?im)^\s*(?:table of )?contents\s*$', page) and entries >= 5:
                start = end = n
            elif start is not None:
                if entries < 15:
                    break
                end = n
        if start is None or end is None:   # (set together)
            start, end = 1, min(30, info['pages'])
    text = subprocess.run(['pdftotext', '-f', str(start), '-l', str(end), '-layout', pdf_path, '-'],
                          capture_output=True, text=True, timeout=60).stdout
    text = re.split(r'(?im)^\s*list of (?:charts|tables|figures|exhibits|illustrations)\s*$', text)[0]
    contents = _parse_printed_contents(text)
    full = subprocess.run(['pdftotext', '-f', str(end + 1), pdf_path, '-'], capture_output=True, text=True,
                          timeout=300).stdout
    # With the layout kept, a heading whose number sits in a margin column is still one line
    full_layout = subprocess.run(['pdftotext', '-f', str(end + 1), '-layout', pdf_path, '-'],
                                 capture_output=True, text=True, timeout=300).stdout
    for e in contents:                       # the words after the title, to place a lost heading
        if e['kind'] in ('section', 'chapter') and e['num']:
            words = r'\W+'.join(re.findall(r'[^\W_]+', e['title']))        # any hyphen or quote variant
            m = re.search(rf'(?im)^\s*{re.escape(e["num"])}\.?\s+{words}\W*$', full) or \
                re.search(rf'(?im)^\s*{re.escape(e["num"])}\.?\s*\n(?:\s*\d*\s*\n){{0,6}}\s*{words}\W*$', full)
            # (the number can stand on its own line, with the page number before the title)
            if m:
                e['opening'] = ' '.join(full[m.end():m.end() + 600].split()[:30])
            else:
                m = re.search(rf'(?im)^\s*{re.escape(e["num"])}\.?\s+{words}\W*$', full_layout)
                if m:
                    e['opening'] = ' '.join(full_layout[m.end():m.end() + 900].split()[:30])
    first_pages = subprocess.run(['pdftotext', '-l', '12', pdf_path, '-'], capture_output=True, text=True,
                                 timeout=60).stdout
    isbn = re.search(r'ISBN(?:-1[03])?:?\s*(?:97[89][-\s]?)?(?:\d[-\s]?){9}[\dX]\b', first_pages)
    return {'pages': info['pages'], 'outline': outline, 'contents': contents, 'isbn': bool(isbn)}


def _parse_printed_contents(text):
    """Entries of a printed table of contents ('2.3 Bars, 25', '3 Labeling   43', 'PART 1  DATA ANALYSIS  21')."""
    entries, pending = [], ''
    for line in text.splitlines():
        line = line.strip()
        if not line or re.fullmatch(r'[ivxlc]+|\d+|.*\bCONTENTS\b.*|Contents', line, re.I):
            continue
        line = (pending + ' ' + line).strip() if pending else line
        part = re.match(r'^PART\s+([IVX\d]+)\s*:?\s+(\D+?)\s*$', line, re.I)
        if part:                                 # a part without a page number
            entries.append({'kind': 'part', 'num': part.group(1), 'title': part.group(2).strip().title()
                            if part.group(2).isupper() else part.group(2).strip(), 'page': ''})
            pending = ''
            continue
        m = re.match(r'^(.*?)(?:,\s*|\s{2,}|\s+)([ivxlc]+|\d+)$', line, re.I)
        if not m:
            pending = '' if len(line.split()) <= 3 and not pending else line   # a label ('Reference') or a
            continue                                                          # title that continues
        pending = ''
        body, page = m.group(1).strip(), m.group(2)
        part = re.match(r'^PART\s+([IVX\d]+)\s*:?\s+(.+)$', body, re.I)
        num = re.match(r'^((?:\d+|[A-Z])(?:\.(?:\d+|[A-Z]))+)\.?\s+(.+)$', body)
        chapter = re.match(r'^(?:Chapter\s+)?(\d+)\.?\s+(.+)$', body, re.I)
        appendix = re.match(r'^Appendix\s+([A-Z])\.?:?\s+(.+)$', body)
        if appendix:
            entries.append({'kind': 'chapter', 'num': appendix.group(1), 'title': appendix.group(2).strip(),
                            'page': page, 'appendix': True})
        elif part:
            entries.append({'kind': 'part', 'num': part.group(1), 'title': part.group(2).strip().title(), 'page': page})
        elif num:
            entries.append({'kind': 'section', 'num': num.group(1), 'title': num.group(2).strip(), 'page': page})
        elif chapter:
            entries.append({'kind': 'chapter', 'num': chapter.group(1), 'title': chapter.group(2).strip(), 'page': page})
        else:
            entries.append({'kind': 'item', 'num': '', 'title': body.title() if body.isupper() else body, 'page': page})
    return entries


def is_book(structure):
    """A book: 50+ pages with an ISBN on its first pages (a single chapter or proceedings paper carries
    its book's ISBN too, hence the length), or 100+ pages with at least three chapters."""
    if not structure:
        return False
    if structure['pages'] >= 50 and structure.get('isbn'):
        return True
    if structure['pages'] < 100:
        return False
    chapters = [e for e in structure['contents'] if e['kind'] == 'chapter']
    numbered = [t for _, t, _ in structure['outline'] if re.match(r'^(?:Chapter\s+)?\d+\b', t, re.I)]
    return len(chapters) >= 3 or len(numbered) >= 3


_BOOK_CAPTION = re.compile(r'^(?:snippet|listing|code|example|exhibit|algorithm|box|figure|table)\s+[\dA-Z]+(?:\.\d+)*\b', re.I)
_BOOK_ITEMS = ('exercises', 'references', 'bibliography', 'notes', 'further reading', 'summary', 'problems')


def fix_book_markdown(md, structure, title=''):
    """Give a converted book consistent structure: Part #, chapter ##, section ### and deeper by numbering,
    titles as printed in the contents; code listings, examples and exercises as text instead of headings;
    empty headings removed; the printed contents replaced by a linked table (see book_contents_table)."""
    contents = structure['contents']
    sections = {e['num']: e for e in contents if e['kind'] == 'section'}
    chapters = {_book_norm(e['title']): e for e in contents if e['kind'] == 'chapter'}
    parts = {_book_norm(e['title']): e for e in contents if e['kind'] == 'part'}
    items = {_book_norm(e['title']) for e in contents if e['kind'] == 'item'}
    out, fence, chapter, level, in_exercises, skipping = [], False, None, 1, False, False
    seen_chapter, passed, skipped = False, set(), []
    entry_key = lambda t: _book_norm(re.sub(r'^(?:part\s+[ivx\d]+\s*:?|chapter\s+\d+\s*[.:]?|appendix\s+[A-Z]\s*[.:]?|'
                                            r'\d+\.?)\s+', '', t, flags=re.I))
    after_contents = entry_key(contents[0]['title']) if contents else ''   # first entry after the contents
    # Before the printed contents (title pages, preface) nothing is a part, chapter or section yet
    body_started = not re.search(r'(?im)^#{1,6}\s*[*_]*(?:table of )?contents[*_]*\s*$', md)
    for line in md.split('\n'):
        if line.lstrip().startswith(('```', '~~~')):
            fence = not fence
        h = None if fence else re.match(r'^(#{1,6})\s*(.*)$', line)
        if not fence and not h and not skipping:     # a section title marker kept as plain or bold text
            lost = re.fullmatch(r'\**\s*(\d+(?:\.(?:\d+|[A-Z]))+)\.?\s+(.+?)\s*\**', line.strip())
            if lost and lost.group(1) in sections and lost.group(1) not in passed \
                    and _book_norm(lost.group(2)) == _book_norm(sections[lost.group(1)]['title']):
                h = re.match(r'^(#)\s*(.*)$', '# ' + lost.group(1) + ' ' + lost.group(2))
        if skipping:                              # the printed contents: up to its first entry's own heading
            if not h or entry_key(clean_heading_text(re.sub(r'[*_]+', '', h.group(2)))) != after_contents:
                skipped.append(line)
                continue
            skipping, skipped, body_started = False, [], True
        if not h:
            out.append(line)
            continue
        # Without emphasis markers (outside formulas): '### ***Why ...?***', '1.3.2.5 *Meta-Strategies*'
        text = clean_heading_text(re.sub(r'(\$[^$]*\$)|[*_]+(?=\S)|(?<=\S)[*_]+', lambda x: x.group(1) or '',
                                         h.group(2).strip()))
        key = _book_norm(re.sub(r'^(?:part\s+[ivx\d]+\s*:?|chapter\s+\d+\s*[.:]?|appendix\s+[A-Z]\s*[.:]?|\d+\.?)\s+',
                                '', text, flags=re.I))
        if not _book_norm(text):
            continue                              # empty or '_____'
        if _book_norm(text) in ('contents', 'table of contents') and not seen_chapter:
            out += ['# Contents', '', '<!-- book contents -->']
            skipping = True
            continue
        if not body_started:                      # title pages and preface: headings as they are
            out.append(f'# {text}')
            continue
        if title and _book_norm(text) == _book_norm(title) and not seen_chapter:
            continue                              # the title page repeats the note's title
        if key in parts:
            e = parts[key]
            out.append(f'# Part {e["num"]}: {e["title"]}')
            level, in_exercises = 1, False
        elif key in chapters and not re.match(r'^\d+\.\d', text):
            e = chapters[key]
            chapter, seen_chapter = e['num'], True
            out.append(f'## Appendix {e["num"]}: {e["title"]}' if e.get('appendix') else f'## {e["num"]} {e["title"]}')
            level, in_exercises = 2, False
        elif m := re.match(r'^(\d+(?:\.(?:\d+|[A-Z]))+)\.?\s', text):
            num = m.group(1)
            if in_exercises and (num not in sections or num in passed):   # exercise 2.1, not section 2.1
                out.append(f'**{num}** {text[len(num):].strip()}')
                continue
            passed.add(num)
            e = sections.get(num)
            depth = min(num.count('.') + 2, 6)
            out.append(f'{"#" * depth} {num} {e["title"] if e else text[len(num):].strip()}')
            level, in_exercises = depth, False
        elif _BOOK_CAPTION.match(text):
            out.append(f'**{text}**')
        elif _book_norm(text) in _BOOK_ITEMS:
            depth = 3 if chapter else 1
            out.append(f'{"#" * depth} {text.title() if text.isupper() else text}')
            level, in_exercises = depth, _book_norm(text) in ('exercises', 'problems')
        elif key in items or not seen_chapter:
            out.append(f'# {text.title() if text.isupper() else text}')   # front and back matter
            level, in_exercises = 1, False
        else:
            out.append(f'{"#" * min(level + 1, 6)} {text}')   # e.g. FAQ questions under their section
    if skipping:                                  # the contents' end was never found: keep everything
        out += skipped
    md, restored = restore_book_headings('\n'.join(out), structure)
    if restored:
        print(f'Restored {restored} section heading{"s" if restored > 1 else ""} the conversion lost', file=sys.stderr)
    return md.replace('<!-- book contents -->', book_contents_table(structure, md))


def restore_book_headings(md, structure):
    """Put back section headings the converter lost: before the paragraph that opens the section in the
    PDF, searched in order after the previous section's heading. Returns (md, number restored)."""
    lines, restored, pos = md.split('\n'), 0, 0
    heads = {_book_norm(t) for t in re.findall(r'^#{1,6} (.+)$', md, re.M)}
    for e in structure['contents']:
        if e['kind'] not in ('section', 'chapter') or not e['num']:
            continue
        head = f'{e["num"]} {e["title"]}'
        found = next((i for i in range(pos, len(lines)) if re.match(r'#{1,6} ', lines[i])
                      and _book_norm(lines[i].lstrip('#')) == _book_norm(head)), None)
        if found is not None:
            pos = found + 1
            continue
        if _book_norm(head) in heads or not e.get('opening'):
            continue
        # The opening's run of longer words: formulas, short words and punctuation differ in the note
        long = lambda t: ' '.join(w for w in _book_norm(t).split() if len(w) > 3)
        key = ' '.join(long(e['opening']).split()[:5])
        at = next((i for i in range(pos, len(lines)) if len(key.split()) >= 4 and not lines[i].startswith('#')
                   and key in long(lines[i])), None)
        if at is None:
            continue
        depth = 2 if e['kind'] == 'chapter' else min(e['num'].count('.') + 2, 6)
        lines[at:at] = [f'{"#" * depth} {head}', '']
        pos, restored = at + 2, restored + 1
    return '\n'.join(lines), restored


def book_contents_table(structure, md):
    """The printed contents as one table, each entry linked to its heading when the note has it."""
    prose = re.sub(r'^(```|~~~).*?^\1[^\n]*$', '', md, flags=re.M | re.S)     # headings outside code
    order = [(len(h), t) for h, t in re.findall(r'^(#{1,6}) (.+)$', prose, re.M)]
    heads = {}
    for _, t in order:
        heads.setdefault(_book_norm(t), t)

    def in_chapter(chapter, title):
        """The chapter's own heading for title (e.g. its Exercises), or None."""
        start = next((i for i, (_, t) in enumerate(order) if t == chapter), None)
        if start is None:
            return None
        for lvl, t in order[start + 1:]:
            if lvl <= order[start][0]:
                return None                       # next chapter or part
            if _book_norm(t) == _book_norm(title):
                return t
        return None

    rows, chapter_head = ['| Section | Title | Page |', '|---|---|---|'], ''
    for e in structure['contents']:
        label = {'part': f'Part {e["num"]}', 'chapter': f'Appendix {e["num"]}' if e.get('appendix') else e['num'],
                 'section': e['num']}.get(e['kind'], '')
        full = f'{label}: {e["title"]}' if e['kind'] == 'part' or e.get('appendix') else \
            (f'{label} {e["title"]}' if label else e['title'])
        target = heads.get(_book_norm(full))
        if e['kind'] == 'chapter':
            chapter_head = target or ''           # a missing chapter heading: no links into the previous one
        own = in_chapter(chapter_head, e['title']) if e['kind'] == 'item' and chapter_head else None
        if own:
            link = f'[[#{chapter_head}#{own}\\|{e["title"]}]]'          # the chapter's own Exercises
        else:
            link = f'[[#{target}\\|{label or e["title"]}]]' if target else (label or e['title'])
        title_cell = e['title'] if label else ''
        rows.append(f'| {link if label else ""} | {title_cell or link} | {e["page"]} |')
    return '\n'.join(rows)


_ISBN13 = '''
import sys, json, isbnlib
out = []
for raw in sys.argv[1:]:
    c = isbnlib.canonical(raw)
    c = isbnlib.to_isbn13(c) if isbnlib.is_isbn10(c) else c
    if isbnlib.is_isbn13(c) and c not in [x[0] for x in out]:
        out.append([c, isbnlib.mask(c) or c])
print(json.dumps(out))
'''


def valid_issn(text):
    """text as a checked ISSN 'NNNN-NNNC' (ISO 3297: mod-11 check digit, X for 10), or ''."""
    d = re.sub(r'[^0-9Xx]', '', text or '').upper()
    if not re.fullmatch(r'\d{7}[\dX]', d):
        return ''
    check = (11 - sum(int(c) * w for c, w in zip(d[:7], range(8, 1, -1))) % 11) % 11
    return f'{d[:4]}-{d[4:]}' if d[7] == ('X' if check == 10 else str(check)) else ''


def paper_isbn(meta, content=''):
    """The ISBN of the book or proceedings a paper appeared in, hyphenated ISBN-13: Crossref's, else an
    'ISBN …' line near the start of the document (conference papers print it). '' when none is valid."""
    candidates = list(meta.get('isbns') or []) + re.findall(r'\bISBN(?:-1[03])?[:\s]+([\d][\d -]{8,16}[\dXx])\b', content[:6000])
    found = isbn13s(candidates[:5]) if candidates else []
    return found[0][1] if found else ''


def paper_issn(doi, meta, content=''):
    """The ISSN of a paper's journal or series: OpenAlex's ISSN-L (the linking ISSN that covers
    the print and online editions), else Crossref's print or electronic ISSN, else an 'ISSN:' line
    near the start of the document itself. '' when none is known."""
    if re.fullmatch(r'10\.17487/rfc\d+', doi, re.IGNORECASE):
        return '2070-1721'                        # the RFC series, which Crossref lists only for some
    try:
        if not doi:
            raise ValueError('no DOI')
        r = curl(f'https://api.openalex.org/works/doi:{quote(doi, safe="/")}?select=primary_location', '-A', CRAWLER_AGENT, max_time=15)
        source = (json.loads(r.stdout or b'{}').get('primary_location') or {}).get('source') or {}
        if issn := valid_issn(source.get('issn_l') or ''):
            return issn
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        pass
    for candidate in meta.get('issns') or []:
        if issn := valid_issn(candidate):
            return issn
    m = re.search(r'\bISSN[:\s]+(\d{4}\s*-?\s*\d{3}[\dXx])\b', content[:6000])
    return valid_issn(m.group(1)) if m else ''


def isbn13s(candidates):
    """Valid ISBNs among candidates as [(digits, hyphenated)], ISBN-10s converted to ISBN-13 (the standard
    since 2007). Hyphens follow the International ISBN Agency's ranges (isbnlib via uv); without uv the
    plain digits of the 13-digit candidates."""
    if not candidates:
        return []
    if shutil.which('uv'):
        try:
            r = subprocess.run(['uv', 'run', '--no-project', '--quiet', '--with', 'isbnlib', 'python', '-c', _ISBN13,
                                *candidates], capture_output=True, text=True, timeout=120)
            return [tuple(x) for x in json.loads(r.stdout.strip().splitlines()[-1])]
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pass
    digits = [re.sub(r'[^\dX]', '', c.upper()) for c in candidates]
    return [(d, d) for d in dict.fromkeys(digits) if len(d) == 13]


# An ISBN as printed: 'ISBN 978-1-107-09114-6 (Hardback)', 'ISBN-13: 9780…', 'ISBN 0-521-…', with en
# dashes, and OCR's letters for digits (978 l l 07091146); a bare 978/979 number counts too
_ISBN_LABELLED = re.compile(r'\bI\s?S\s?B\s?N(?:[-\s]?1[03])?\s*(?:\([^)\n]{0,30}\)\s*)?[:\uff1a]?\s*'
                            r'((?:[\dlIOo][-\u2010-\u2015\s]?){9,16}[\dXxlIOo])', re.I)
_ISBN_BARE = re.compile(r'\b97[89](?:[-\u2010-\u2015\s]?[\dlIO]){10}\b')


def _isbn_candidates(text):
    """ISBN candidates printed in text, OCR's letters read as digits; isbn13s() keeps the valid ones."""
    found = _ISBN_LABELLED.findall(text) + _ISBN_BARE.findall(text)
    return [c.translate(str.maketrans('lIOo', '1100')) for c in found]


def ai_json(prompt, timeout=60):
    """A JSON object from the AI provider (AI_LLM), else from the Claude CLI; {} when neither answers."""
    raw = None
    if AI_API_KEY or AI_LLM == 'ollama':
        try:
            raw = ai_request(prompt, timeout=timeout, json_reply=True)
        except Exception as e:
            print(f'{AI_LLM} failed ({e}) — falling back to Claude...', file=sys.stderr)
    if raw is None:
        cmd = ['claude', '-p', prompt, '--output-format', 'text'] + (['--model', AI_FALLBACK_MODEL] if AI_FALLBACK_MODEL else [])
        try:
            raw = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
    try:
        data = json.loads(re.sub(r'^```(?:json)?\s*|\s*```$', '', (raw or '').strip()))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _loc_lookup(isbn):
    """Title, authors, publisher and year for an ISBN from the Library of Congress catalogue (SRU,
    MODS records; loc.gov's JSON API turns scripts away); {} when it has no record."""
    import xml.etree.ElementTree as ET
    try:
        r = curl(f'http://lx2.loc.gov:210/lcdb?version=1.1&operation=searchRetrieve&query=bath.isbn={isbn}'
                 '&maximumRecords=1&recordSchema=mods', max_time=20)
        mods = ET.fromstring(r.stdout).find('.//{http://www.loc.gov/mods/v3}mods')
    except (OSError, subprocess.SubprocessError, ET.ParseError):
        return {}
    if mods is None:
        return {}
    ns = {'m': 'http://www.loc.gov/mods/v3'}
    def name(text):   # 'Cartea, Álvaro.' / 'Smith, John, 1950-' -> 'Álvaro Cartea' / 'John Smith'
        parts = [p.strip(' .') for p in unicodedata.normalize('NFC', text).split(',')]
        parts = [p for p in parts if p and not re.fullmatch(r'[\d\s-]+', p)]
        return _clean_author(' '.join(parts[1:2] + parts[:1]) if len(parts) > 1 else (parts[0] if parts else ''))
    authors = []
    for n in mods.findall('m:name[@type="personal"]', ns):
        roles = [t.text or '' for t in n.findall('.//m:roleTerm', ns)]
        roles = [r.strip(' .,') for r in roles if r.strip(' .,')]   # co-authors often carry no role
        if n.get('usage') == 'primary' or not roles or any(re.match(r'(?:author|editor|creator)', r, re.I) for r in roles):
            authors.append(name(' '.join(t.text or '' for t in n.findall('m:namePart', ns) if not t.get('type'))))
    publisher = next((a.findtext('m:namePart', '', ns) for a in mods.findall('.//m:originInfo/m:agent', ns)
                      if 'publisher' in ' '.join(t.text or '' for t in a.findall('.//m:roleTerm', ns))), '') \
        or mods.findtext('.//m:originInfo/m:publisher', '', ns)
    year = re.search(r'\d{4}', ' '.join(d.text or '' for d in mods.findall('.//m:originInfo/m:dateIssued', ns)))
    return {'title': (mods.findtext('m:titleInfo/m:title', '', ns) or '').strip(' /:'), 'authors': [a for a in authors if a],
            'publisher': publisher.strip(' ,:;'), 'published': year.group(0) if year else ''}


def _isbn_lookup(isbn):
    """Title, authors, publisher and year for an ISBN-13, combined from Open Library, the Library of
    Congress and Google Books: the authors from the source that lists the most (LOC keeps only the
    main author as a name), every other field from the first that has it; {} when none knows it."""
    found = []
    try:
        data = json.loads(curl(f'https://openlibrary.org/api/books?bibkeys=ISBN:{isbn}&format=json&jscmd=data',
                               max_time=15).stdout or b'{}').get(f'ISBN:{isbn}')
    except (OSError, subprocess.SubprocessError, ValueError):
        data = None
    if data:
        year = re.search(r'\d{4}', data.get('publish_date', ''))
        found.append({'title': data.get('title', ''), 'authors': [a['name'] for a in data.get('authors', [])],
                      'publisher': (data.get('publishers') or [{}])[0].get('name', ''),
                      'published': year.group(0) if year else ''})
    found.append(_loc_lookup(isbn))
    try:
        items = json.loads(curl(f'https://www.googleapis.com/books/v1/volumes?q=isbn:{isbn}',
                                max_time=15).stdout or b'{}').get('items') or []
    except (OSError, subprocess.SubprocessError, ValueError):
        items = []
    if items:
        v = items[0].get('volumeInfo') or {}
        found.append({'title': v.get('title', ''), 'authors': v.get('authors') or [], 'publisher': v.get('publisher', ''),
                      'published': (v.get('publishedDate') or '')[:10]})
    found = [f for f in found if f]
    if not found:
        return {}
    first = lambda k: next((f[k] for f in found if f.get(k)), '')
    return {'title': first('title'), 'authors': max((f.get('authors') or [] for f in found), key=len),
            'publisher': first('publisher'), 'published': first('published')}


def book_metadata(pdf_path):
    """Author(s), publisher, publication date and ISBN-13 of a book: the ISBN printed on its first pages
    (any form, OCR slips repaired), looked up in Open Library, the Library of Congress or Google Books;
    what is still missing is
    read from the title and copyright pages by the AI model, and kept only when the PDF shows it (a
    name's last name, the year). {} when nothing is found."""
    text = subprocess.run(['pdftotext', '-l', '12', pdf_path, '-'], capture_output=True, text=True,
                          timeout=60).stdout
    meta, isbns = {}, isbn13s(_isbn_candidates(text))
    for isbn, hyphenated in isbns:
        if found := _isbn_lookup(isbn):
            meta = {**found, 'isbn': hyphenated}
            break
    if isbns and not meta:
        meta = {'isbn': isbns[0][1]}      # a valid ISBN no catalogue knows: still the book's number
    if not (meta.get('authors') and meta.get('publisher') and meta.get('published')) and text.strip():
        pages = re.sub(r'[ \t]+', ' ', text)[:15000]
        ai = ai_json(f"""These are the first pages of a book (title page, copyright page). Return ONLY a JSON object:
{{"authors": ["First Last", ...], "publisher": "...", "published": "YYYY or YYYY-MM-DD", "isbn": "..."}}
Rules:
- authors: the people named as authors (or editors) on the title page, as "First Last"; an organisation only when no person is named
- published: the publication date of this edition as printed (copyright year or "first published"), not a reprint year
- isbn: the ISBN of this edition when printed, else ""
- use "" or [] for anything the pages do not show; never guess

{pages}""", timeout=90)
        seen = text.lower()
        authors = [a for a in ai.get('authors') or [] if isinstance(a, str) and a.split()
                   and a.split()[-1].lower().strip('.,') in seen]
        published = str(ai.get('published') or '')
        published = published if re.fullmatch(r'\d{4}(-\d{2}(-\d{2})?)?', published) and published[:4] in text else ''
        publisher = str(ai.get('publisher') or '')
        if not meta.get('authors'):
            meta['authors'] = authors
        if not meta.get('published'):
            meta['published'] = published
        if not meta.get('publisher') and publisher and publisher.split()[0].lower() in seen:
            meta['publisher'] = publisher
        if not meta.get('isbn') and (more := isbn13s(_isbn_candidates(f"ISBN {ai.get('isbn') or ''}"))):
            meta['isbn'] = more[0][1]
    if not any(meta.get(k) for k in ('authors', 'publisher', 'published', 'isbn')):
        return {}
    return {'title': meta.get('title', ''), 'authors': meta.get('authors') or [], 'publisher': meta.get('publisher', ''),
            'published': meta.get('published', ''), 'isbn': meta.get('isbn', '')}


def book_index(pdf_path, structure):
    """The book's back-of-book index as a nested Markdown list, read from the PDF's text layer: each page
    split into its columns, main entries at the column edge, sub-entries indented, wrapped lines indented
    further, '(Continued)' column heads joined to their entry. None when there is no recognisable index."""
    pages = structure['pages']
    start = next((p for _, t, p in structure['outline'] if _book_norm(t) in ('index', 'subject index')), None)
    texts = {}
    if start is None:                            # no bookmark: a page near the end headed 'Index'
        for n in range(max(1, pages - 40), pages + 1):
            texts[n] = subprocess.run(['pdftotext', '-f', str(n), '-l', str(n), '-layout', pdf_path, '-'],
                                      capture_output=True, text=True, timeout=60).stdout
            if re.match(r'\s*(?:subject\s+)?index\s*$', next((l for l in texts[n].split('\n') if l.strip()), ''), re.I):
                start = n
                break
    if start is None:
        return None
    entries = []                                  # [level, text]
    for n in range(start, pages + 1):
        text = texts.get(n) or subprocess.run(['pdftotext', '-f', str(n), '-l', str(n), '-layout', pdf_path, '-'],
                                              capture_output=True, text=True, timeout=60).stdout
        lines = [l.rstrip() for l in text.split('\n')]
        lines = [l for l in lines if l.strip() and not re.fullmatch(r'\s*(?:\d+\s+)?(?:subject\s+)?index(?:\s+\d+)?\s*', l, re.I)
                 and not re.match(r'\s*page numbers (?:followed|in)', l, re.I)]
        # where the second column starts: the leftmost position, past the middle, at which text follows a gap
        starts = [m.end() for l in lines for m in re.finditer(r'\S {2,}(?=\S)', l) if m.end() > 25]
        split = min((p for p in set(starts) if starts.count(p) >= 3), default=None)
        columns = [[l[:split].rstrip() for l in lines], [l[split:].rstrip() for l in lines]] if split else [lines]
        for col in columns:
            col = [l for l in col if l.strip()]
            if not col:
                continue
            base = min(len(l) - len(l.lstrip()) for l in col)
            for l in col:
                rel, t = len(l) - len(l.lstrip()) - base, l.strip()
                cont = re.match(r'(.+?)\s*\((?:continued|cont\.?)\)$', t, re.I)
                if cont:                          # 'Backtesting (Continued)': its sub-entries follow
                    if not entries or _book_norm(entries[-1][1]) != _book_norm(cont.group(1)):
                        mains = [e for e in entries if e[0] == 0]
                        if not mains or not _book_norm(mains[-1][1]).startswith(_book_norm(cont.group(1))):
                            entries.append([0, cont.group(1)])
                    continue
                if rel >= 4 and entries:          # a wrapped line
                    prev = entries[-1][1]
                    entries[-1][1] = prev[:-1] + t if prev.endswith('-') and t[:1].islower() else f'{prev} {t}'
                elif rel >= 1 and entries:
                    entries.append([1, t])
                else:
                    entries.append([0, t])
    # A '(Continued)' that wrapped onto the next line: drop the repeated entry, its sub-entries then
    # follow the original one
    kept, last_main = [], ''
    for lvl, t in entries:
        cont = re.match(r'(.+?)\s*\((?:continued|cont\.?)\)$', t, re.I)
        if cont and lvl == 0 and _book_norm(cont.group(1)) == _book_norm(last_main):
            continue
        if cont:
            t = cont.group(1)
        if lvl == 0:
            last_main = t
        kept.append((lvl, t))
    if len(kept) < 30:
        return None
    return '\n'.join(('  - ' if lvl else '- ') + re.sub(r'\s{2,}', ' ', t) for lvl, t in kept)


def bookify_note(note, pdf_path, structure=None):
    """Turn a note built from a book PDF into a book note: structure fixed by fix_book_markdown, the
    Index callout rebuilt from it, and author/publisher/year from the ISBN. Returns (note, structure)."""
    structure = structure or book_structure(pdf_path)
    if not structure:
        return note, None
    # frontmatter | title, summary (and the old Index callout) | divider | body
    fm_end = note.find('\n---\n', 4) + 5
    summary = re.search(r'^## Summary\n', note[fm_end:], re.M)
    if fm_end < 5 or not summary:
        return note, structure
    div = note.find('\n---\n', fm_end + summary.end())
    if div < 0:
        return note, structure
    fm, top, sep, body = note[:fm_end], note[fm_end:div], '\n---\n', note[div + 5:]
    top = re.sub(r'\n> \[!note\]-? (?:Index|Contents)\n(?:>.*\n?)*', '\n', top)
    title = re.search(r'^title: "(.*)"$', fm, re.M)
    body = fix_book_markdown(body, structure, title.group(1) if title else '')
    # The back-of-book index, rebuilt from the PDF: converters lose its columns and indentation
    index_list = book_index(pdf_path, structure)
    heads = list(re.finditer(r'^(#{1,6}) (?:subject )?index\s*$', body, re.M | re.I))
    if index_list and heads:
        h = heads[-1]
        end = re.search(rf'^#{{1,{len(h.group(1))}}} ', body[h.end():], re.M)
        end = h.end() + end.start() if end else len(body)
        note_line = re.search(r'^\*?page numbers (?:followed|in).*$', body[h.end():end], re.M | re.I)
        body = (body[:h.end()] + '\n\n' + (note_line.group(0) + '\n\n' if note_line else '') + index_list + '\n'
                + ('\n' + body[end:] if end < len(body) else ''))
    index = build_index(body, min_level=1)
    callout = ('\n' + _toc_section(index, 'Index').rsplit('\n\n---', 1)[0] + '\n') if index else ''
    meta = book_metadata(pdf_path)
    if meta:
        extra = ['author:\n' + '\n'.join(f'  - {yaml_str(a)}' for a in meta['authors'])] if meta['authors'] and 'author:' not in fm else []
        extra += [frontmatter_field('published', meta['published'])] if meta['published'] and 'published:' not in fm else []
        extra += [frontmatter_field('publication', meta['publisher'])] if meta['publisher'] and 'publication:' not in fm else []
        extra += [f'isbn: "{meta["isbn"]}"'] if meta['isbn'] and 'isbn:' not in fm else []
        if extra:
            fm = re.sub(r'(\ndescription: .*\n)', lambda x: x.group(1) + '\n'.join(e for e in extra if e) + '\n', fm, count=1)
    return fm + top.rstrip('\n') + '\n' + callout + sep + body, structure


def as_book(note, args, source=None, meta=None):
    """(note, True) as a book note (bookify_note) with --as book, or when the PDF is a book (is_book);
    (note, False) otherwise and with --as doc/paper. source/meta: where the PDF is, as for save_original_pdf."""
    if args.as_type in ('doc', 'paper'):
        return note, False
    if not args.book and source is None and not (meta or {}).get('pdf'):
        return note, False                     # e.g. an arXiv paper converted from its LaTeX source
    data = original_pdf_bytes(source, meta)
    if not data:
        return note, False
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'book.pdf')
        with open(path, 'wb') as f:
            f.write(data)
        if not args.book:
            pages = re.search(r'^Pages:\s+(\d+)', subprocess.run(['pdfinfo', path], capture_output=True,
                                                               text=True).stdout, re.M)
            if not pages or int(pages.group(1)) < 50:
                return note, False
        structure = book_structure(path)
        if not (args.book or is_book(structure)):
            return note, False
        print('Book: fixing its structure from the bookmarks and printed contents...', file=sys.stderr)
        return bookify_note(note, path, structure)[0], True


# Words that mark an organisation, in English, Dutch, German, French, Spanish, Portuguese and Italian
_ORGANISATION = re.compile(
    r'\b(?:Company|Co|Corp(?:oration)?|Inc|Ltd|LLC|plc|GmbH|AG|SA|S\.A|SpA|NV|BV|Bank|Banco|Banca|Banque|Trust|'
    r'Group|Grupo|Gruppo|Groupe|Gruppe|Groep|Universit\w*|Universidad\w*|Universiteit|Institut\w*|Istituto|'
    r'Association|Asociaci\w+|Associa\w+|Vereniging|Verein|Verband|Society|Soci[eé]t[eé]|Sociedad|Societ[aà]|'
    r'Gesellschaft|Council|Conseil|Consejo|Consiglio|Raad|Committee|Comit[eé]|Agency|Agence|Agencia|Agenzia|Agentur|'
    r'Foundation|Fundaci[oó]n|Funda[cç][aã]o|Fondazione|Fondation|Stiftung|Stichting|Organi[sz]a\w+|Office|Oficina|'
    r'Bureau|Department|Departamento|Ministry|Minist\w+|Board|Commission|Comisi[oó]n|Commissione|Kommission|Commissie|'
    r'Press|Verlag|Editorial|[EÉ]ditions|Editora|Editore|Uitgeverij)\b\.?', re.I)


# Articles (skipped before an organisation's first word) and the small words between its main words
# ('Bank for International Settlements' -> bank-international), after _slug(): für -> fur, à -> a.
# English, Dutch, German, French, Spanish, Portuguese, Italian
_ARTICLES = {'the', 'a', 'an', 'de', 'het', 'een', 'der', 'die', 'das', 'ein', 'eine', 'le', 'la', 'les', 'l', 'un',
             'une', 'el', 'los', 'las', 'una', 'o', 'os', 'as', 'um', 'uma', 'il', 'lo', 'gli', 'i', 'uno'}
_LINK_WORDS = _ARTICLES | {
    'of', 'for', 'and', 'on', 'in', 'with', 'to', 'at', 'by', 'from', 'into', 'upon', 'or',
    'van', 'voor', 'en', 'met', 'te', 'op', 'bij', 'aan', 'uit',
    'und', 'fur', 'mit', 'zu', 'zur', 'zum', 'von', 'vom', 'im', 'am', 'aus', 'bei',
    'du', 'des', 'et', 'pour', 'sur', 'au', 'aux', 'avec', 'dans', 'par',
    'del', 'y', 'e', 'con', 'para', 'por', 'al',
    'do', 'da', 'dos', 'das', 'com', 'em', 'no', 'na', 'nos', 'nas',
    'di', 'della', 'dello', 'dei', 'delle', 'degli', 'per', 'nel', 'nella'}


def _author_slug(name):
    """The file-name part for an author: a person's last name, an organisation's first word after any
    article, and the next meaningful one too when that word is short or only names the kind of
    organisation ('Morgan Guaranty Trust Company' -> morgan, 'The MIT Press' -> mit-press,
    'Banco de España' -> banco-espana)."""
    words = name.split()
    if not words:
        return ''
    if not _ORGANISATION.search(name):
        return _slug(words[-1])
    words = [w for w in (_slug(w) for w in words) if w]
    while len(words) > 1 and words[0] in _ARTICLES:
        words.pop(0)
    second = next((w for w in words[1:] if w not in _LINK_WORDS), '')
    # a short first word, or one that only says what kind of organisation it is (Banco de España)
    generic = _ORGANISATION.fullmatch(words[0])
    return f'{words[0]}-{second}' if second and (len(words[0]) < 5 or generic) else words[0]


def book_filename(args, note):
    """{first author's last name}-{AI filename from the title} for a book (or a paper without a DOI),
    unless --filename is given."""
    if args.filename:
        return args.filename
    title = re.search(r'^title: "(.*)"$', note, re.M)
    author = re.search(r'^author:\n  - "(.*)"$', note, re.M)
    ai_name = generate_filename(title.group(1) if title else '')
    last = _author_slug(author.group(1)) if author else ''
    return f'{last}-{ai_name}' if last else ai_name


def in_background(fn, *args, **kwargs):
    """Start fn(*args, **kwargs) in a thread and return its Future (.result() waits for it).
    Used to run the filename AI call while the note is being built."""
    ex = ThreadPoolExecutor(1)
    future = ex.submit(fn, *args, **kwargs)
    ex.shutdown(wait=False)
    return future


def read_only(args):
    """No --project and no --category: print the content instead of saving it."""
    return args.project is None and args.category is None


def print_note(note):
    """Print a built note without its frontmatter (read-only mode)."""
    print(re.sub(r'^---\n.*?\n---\n\n?', '', note, count=1, flags=re.DOTALL).strip())


def _note_urls(text):
    """The url: values in a note's frontmatter."""
    m = re.search(r'^url:\n((?:  - [^\n]+\n)+)', text[:4000], re.M)
    return {u.strip('"') for u in re.findall(r'  - (.+)', m.group(1))} if m else set()


def free_filename(save_dir, filename, note, source_url=None):
    """filename, or filename-2, -3… when a note of that name already holds another source, so a
    note never overwrites a different one (a note from the same source is replaced: a re-fetch).
    Without a title (untitled), the name comes from the URL instead (rfc6298, page name)."""
    if filename == 'untitled' and source_url:
        path = urlparse(source_url).path.rstrip('/')
        filename = _slug(os.path.splitext(os.path.basename(path))[0] or urlparse(source_url).netloc) or filename
    name, n, urls = filename, 1, _note_urls(note) | ({source_url} if source_url else set())
    while os.path.exists(path := os.path.join(save_dir, f'{name}.md')):
        with open(path, encoding='utf-8', errors='replace') as f:
            if _note_urls(f.read(4000)) & urls:
                break
        n += 1
        name = f'{filename}-{n}'
    if name != filename:
        print(f'{filename}.md already holds another page — saving as {name}.md', file=sys.stderr)
    return name


def save_note(note, args, subdir, filename, images_dict=None, source_url=None, finish=None, copies=None):
    """Write a note to {vault}/[category/][project/]{subdir}/{filename}.md, with its images in img/
    (copies: see download_images).
    finish(note, save_dir, filename) can change the note just before it is written. Returns the
    folder and the filename used (free_filename may add -2 so another note isn't overwritten)."""
    save_dir = get_save_dir(get_vault_path(), args.category, args.project, subdir)
    os.makedirs(save_dir, exist_ok=True)
    filename = free_filename(save_dir, filename, note, source_url)
    if ENABLE_IMAGES:
        note = download_images(note, save_dir, filename, images_dict=images_dict, source_url=source_url,
                               copies=copies)
    if finish:
        note = finish(note, save_dir, filename)
    note = label_lists(drop_empty_quotes(fix_reference_list(_dedup_note_tags(markdown_for_html(note)))))
    with open(os.path.join(save_dir, f'{filename}.md'), 'w', encoding='utf-8') as f:
        f.write(note)
    print(f'Saved to {format_saved_path(args.category, args.project, subdir, filename)}')
    return save_dir, filename


def paper_filename(args, meta):
    """{first author's last name}-{AI filename from the title}, for an RFC after its number
    ({05d}-), unless --filename is given."""
    if args.filename:
        return args.filename
    authors   = meta.get('authors', [])
    last_name = _author_slug(authors[0]) if authors else ''
    rfc       = re.fullmatch(r'10\.17487/rfc(\d+)', meta.get('doi') or '', re.IGNORECASE)
    ai_name   = generate_filename(meta.get('title', ''), 3 if rfc else None)
    name      = f'{last_name}-{ai_name}' if last_name else ai_name
    return f'{int(rfc.group(1)):05d}-{name}' if rfc else name   # RFCs: 08633-reilly-ntp-best-practices


def doi_link(text):
    """A plain DOI ('10.17487/RFC6298', 'doi:10.17487/RFC6298') as its https://doi.org/ link;
    anything else unchanged."""
    m = re.fullmatch(r'\s*(?:doi:\s*)?(10\.\d{4,9}/\S+?)\s*', text, re.IGNORECASE)
    return f'https://doi.org/{m.group(1)}' if m else text


def parse_args(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument('url_pos',    nargs='*', default=[], metavar='URL')
    parser.add_argument('--url',      default=None)
    parser.add_argument('--project',  default=None)
    parser.add_argument('--category', default=None, help=argparse.SUPPRESS)   # optional parent folder above --project
    parser.add_argument('--created',  default=None)
    # --filename, --method, --doi, --pages and --as: once = for every link, or once per link in the
    # same order ('' = none for that link); see PER_LINK
    parser.add_argument('--filename', action='append', default=None, help='name of the note (without .md)')
    parser.add_argument('--method',   action='append', default=None,
                        help='articles: one of ' + ', '.join(METHODS))
    _num = lambda unit: (lambda s: int(re.sub(rf'(?i){unit}$', '', s.strip())))
    parser.add_argument('--download', action='store_true',
                        help='YouTube: also save the video to vid/ and embed the local file')
    parser.add_argument('--video-quality', type=_num('p'), default=None, metavar='HEIGHT',
                        help='max video height, e.g. 720 or 720p; 0 = audio only, saved to aud/ '
                             '(implies --download; default: highest)')
    parser.add_argument('--audio-quality', type=_num('k'), default=None, metavar='KBPS',
                        help='max audio bitrate in kbps, e.g. 64 or 64k; 0 = video without sound '
                             '(implies --download; default: highest)')
    parser.add_argument('--doi', action='append', default=None,
                        help='PDFs: the paper\'s DOI when it is known (e.g. a PDF saved from a shadow); '
                             'saves it as a paper without searching')
    parser.add_argument('--pages', action='append', default=None, metavar='FIRST-LAST',
                        help='PDFs: convert only these pages, e.g. 305-393 (1-based, as in a PDF viewer); '
                             'for debugging or filling in part of a book')
    parser.add_argument('--as', dest='as_type', action='append', default=None, metavar='{doc,paper,book}',
                        help='PDFs: save as this type instead of detecting it: doc (docs/, no DOI or book '
                             'detection), paper (papers/, also without a DOI) or book (books/, book structure)')
    parser.add_argument('--source', action='append', default=None, metavar='URL',
                        help='saved pages and PDFs: the link the file was saved from, for the note '
                             '(saved pages: else the address the file names, if any)')
    parser.add_argument('--retry-images', action='store_true',
                        help='the links are saved notes: get the images they still link to on the web again '
                             '(open the page in Safari first, so they come from its cache)')
    parser.add_argument('--keep-pdf', action=argparse.BooleanOptionalAction, default=None,
                        help='papers and PDFs: also save the original PDF next to the note, with the same name '
                             '(default: KEEP_PDF)')
    args = parser.parse_args(argv)
    args.urls = [doi_link(u) for u in ([args.url] if args.url else []) + args.url_pos]
    if not args.urls:
        parser.error('URL required as first argument or via --url')
    args.per_link = {}
    for opt, dest, allowed in PER_LINK:
        values = getattr(args, dest) or []
        if len(values) > 1 and len(values) != len(args.urls):
            parser.error(f'give {opt} once (for every link) or once per link in the same order '
                         f'({len(args.urls)} links, {len(values)} values)')
        if allowed and (bad := [v for v in values if v and v not in allowed]):
            parser.error(f'{opt}: {bad[0]!r} is not one of {", ".join(allowed)}')
        if opt == '--filename' and values and len(args.urls) > 1:
            names = [v for v in values if v]
            if len(values) == 1 or len(set(names)) != len(names):
                parser.error('--filename: each link needs its own name')
        args.per_link[opt] = values
        setattr(args, dest, (values[0] or None) if values and len(args.urls) == 1 else None)
    if args.video_quality == args.audio_quality == 0:
        parser.error('--video-quality and --audio-quality cannot both be 0')
    # 0 is a valid value (skip that track), so test for None rather than truthiness
    if args.video_quality is not None or args.audio_quality is not None:
        args.download = True
    args.book = args.as_type == 'book'
    global AS_TYPE, PDF_SOURCE
    AS_TYPE = args.as_type
    PDF_SOURCE = args.source if args.source and len(args.urls) == 1 else None
    if args.pages:
        m = re.fullmatch(r'\s*(\d+)\s*-\s*(\d+)\s*', args.pages)
        if not m or int(m.group(1)) > int(m.group(2)):
            parser.error('--pages needs a range like 305-393')
        global PAGE_RANGE
        PAGE_RANGE = f'{m.group(1)}-{m.group(2)}'
    if args.keep_pdf is None:
        args.keep_pdf = KEEP_PDF
    if not args.created:
        args.created = datetime.now().date().isoformat()
    return args


def route_academia(url, args):
    """Academia.edu: save the page's PDF, or continue with the paper's DOI through the shadow.
    Returns (url to continue with or None when done, the paper's DOI if found)."""
    print('Detected Academia.edu page — extracting PDF URL...', file=sys.stderr)
    pdf_url, academia_doi = extract_academia_pdf_url(url)
    if pdf_url:
        print(f'Found PDF: {pdf_url}', file=sys.stderr)
        note, images_dict, meta = build_pdf(pdf_url, args.project, args.created, skip_doi=True)
        if not note:
            return None, academia_doi
        if read_only(args):
            print_note(note)
            return None, academia_doi
        filename = args.filename or generate_filename(meta.get('title', ''))
        save_dir, filename = save_note(note, args, 'docs', filename, images_dict, source_url=pdf_url)
        if args.keep_pdf:
            save_original_pdf(save_dir, filename, source=pdf_url)
        return None, academia_doi
    if ENABLE_PAPER and academia_doi and SHADOW_BASE_URL:
        print(f'PDF not publicly available — trying shadow for DOI {academia_doi}...', file=sys.stderr)
        # Continue with the paper pipeline
        return SHADOW_BASE_URL.rstrip('/') + '/' + academia_doi, academia_doi
    msg = 'PDF requires login.'
    if academia_doi:
        msg += f' DOI: {academia_doi}'
    msg += ' Download the PDF manually and pass the local file location to defuddle.'
    print(msg, file=sys.stderr)
    return None, academia_doi


def paper_url(url, raw_url):
    """Rewrite paper links (SSRN, arXiv PDF/HTML, publisher and index pages, shadow,
    doi.org variants) to the form the paper pipeline expects. Returns None to stop."""
    if not ENABLE_PAPER:
        return url
    # IETF drafts that became an RFC: the Datatracker redirects /doc/draft-… to /doc/rfcN/
    if (urlparse(raw_url).netloc.lower().endswith('ietf.org')
            and re.search(r'/doc/(?:html/)?draft-', urlparse(raw_url).path)):
        final = curl(raw_url, '-o', os.devnull, '-w', '%{url_effective}', text=True).stdout.strip()
        if _RFC_PATH.search(urlparse(final).path):
            print(f'Draft became an RFC — using {final}...', file=sys.stderr)
            url = raw_url = final
    # SSRN: derive DOI from abstract_id
    if is_ssrn_url(url):
        ssrn_doi = extract_ssrn_doi(url)
        if not ssrn_doi:
            print('Could not extract abstract_id from SSRN URL.', file=sys.stderr)
            return None
        print(f'Detected SSRN paper — using DOI {ssrn_doi}...', file=sys.stderr)
        url = f'https://doi.org/{ssrn_doi}'

    # arXiv PDF and HTML links: use the abstract page, so the LaTeX source route is tried
    m = re.match(r'https?://(?:www\.)?arxiv\.org/(?:pdf|html)/(\d{4}\.\d{4,5}(?:v\d+)?)(?:\.pdf)?/?$', raw_url)
    if m:
        url = f'https://arxiv.org/abs/{m.group(1)}'

    # Publisher and paper-index pages (ScienceDirect, Wiley, PubMed, ...): find the DOI
    elif is_paper_site(raw_url):
        pub_doi = paper_site_doi(raw_url)
        if pub_doi:
            print(f'Detected paper page — using DOI {pub_doi}...', file=sys.stderr)
            url = f'https://doi.org/{pub_doi}'
        else:
            print('Paper page detected but no DOI found (the site may block scripts); '
                  'pass the DOI link instead. Reading it as an article...', file=sys.stderr)

    # Normalize shadow URLs to canonical doi.org form
    if is_shadow_url(url):
        doi_part = extract_doi_from_shadow(url)
        if doi_part:
            url = f'https://doi.org/{doi_part}'
        else:
            print('Shadow URL detected but no DOI found in path.', file=sys.stderr)

    # Normalize doi.org URLs to canonical form (strip dx., www., etc.)
    if 'doi.org' in url and 'arxiv.org' not in url:
        doi_part = extract_doi(url)
        if doi_part:
            url = f'https://doi.org/{doi_part}'
    return url


def save_paper(url, args, academia_doi=None, pdf_file=None, converted=None, pdf_source=None):
    """Academic papers (DOI / arXiv / shadow) → papers/. pdf_file and converted reuse a PDF
    and its conversion that the caller already has; pdf_source is where that PDF came from."""
    if read_only(args):
        note, _, _ = build_paper(url, None, args.created, pdf_file=pdf_file, converted=converted)
        if note:
            print_note(note)
        return
    note, images_dict, meta = build_paper(url, args.project, args.created, pdf_file=pdf_file, converted=converted)
    if not note:
        if academia_doi:
            print(f'Paper not found in shadow either. Download the PDF manually and pass the local file location to defuddle. DOI: {academia_doi}', file=sys.stderr)
        return
    note, book = as_book(note, args, None if pdf_file is None else pdf_file, meta)
    filename = book_filename(args, note) if book else paper_filename(args, meta)
    rfc = re.fullmatch(r'10\.17487/rfc\d+', meta.get('doi') or '', re.IGNORECASE)
    subdir = 'books' if book else 'rfcs' if rfc else 'papers'
    save_dir, filename = save_note(note, args, subdir, filename, images_dict, source_url=pdf_source or url)
    if args.keep_pdf and not meta.get('web_text'):   # a document read from a web page has no PDF
        if pdf_source and not meta.get('pdf'):
            save_original_pdf(save_dir, filename, source=pdf_source)
        else:
            save_original_pdf(save_dir, filename, meta=meta)


def save_pdf(url, args):
    """Plain PDFs (links and local files): scan the first pages for a DOI and continue as a paper
    when there is one, else save the PDF's text to docs/."""
    meta: dict
    if args.doi:   # DOI given: no need to search for it
        doi = re.sub(r'^(https?://(dx\.)?doi\.org/|doi:)', '', args.doi.strip(), flags=re.I)
        note, images_dict, meta = None, None, {'redirect_doi': doi}
        if os.path.isabs(url):
            with open(url, 'rb') as f:
                meta['pdf_bytes'] = f.read()
            _set_pdf_name(url)
    else:
        note, images_dict, meta = build_pdf(url, args.project, args.created)

    if meta and meta.get('redirect_doi'):
        # First page had a DOI — continue as a paper, reusing the PDF we already have
        pdf_file = None
        if meta.get('pdf_bytes'):
            fd, pdf_file = tempfile.mkstemp(suffix='.pdf')
            with os.fdopen(fd, 'wb') as f:
                f.write(meta['pdf_bytes'])
        try:
            save_paper(f'https://doi.org/{meta["redirect_doi"]}', args, pdf_file=pdf_file,
                       converted=meta.get('converted'), pdf_source=args.source or url)
        finally:
            if pdf_file:
                os.remove(pdf_file)
        return
    if not note:
        return
    if read_only(args):
        print_note(note)
        return
    note, book = as_book(note, args, None if meta.get('pdf') else url, meta)
    if not book:
        note = drop_printed_contents(note)        # a book gets a linked contents table instead
    paper = args.as_type == 'paper'               # --as paper without a DOI: a paper all the same
    filename = book_filename(args, note) if book or paper else (args.filename or generate_filename(meta.get('title', '')))
    subdir = 'books' if book else 'papers' if paper else 'docs'
    save_dir, filename = save_note(note, args, subdir, filename, images_dict, source_url=args.source or url)
    if args.keep_pdf:
        if meta and meta.get('pdf'):
            save_original_pdf(save_dir, filename, meta=meta)
        else:
            save_original_pdf(save_dir, filename, source=url)


def save_podcast(url, args):
    """Apple Podcasts: local TTML transcript, no HTTP cascade needed → transcripts/."""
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
    if read_only(args):
        for chunk in parse_ttml(ttml_path):
            speaker_label = re.sub(r'SPEAKER_(\d+)', r'Speaker \1', chunk['speaker'])
            print(f'[{fmt_tc(chunk["time"])}] **{speaker_label}:** {chunk["text"]}')
        return
    meta  = get_podcast_metadata(episode_id, apple_show_id(url))
    show  = meta.get('show', '')
    title = meta.get('title', '')
    # Strip words containing digits (e.g. "S10E5", "256") from episode title
    cleaned_title = ' '.join(w for w in title.split() if not re.search(r'\d', w)).strip()
    show_slug = in_background(generate_filename, show, max_words=2) if show and not args.filename else None
    ep_slug   = None if args.filename else in_background(generate_filename, cleaned_title or title)
    # Canonical URL: keep only ?i= param
    clean_pod_url = re.sub(r'[?&]i=(\d+).*', r'?i=\1', url)
    note = build_apple_podcast(clean_pod_url, args.project, args.created, ttml_path, meta=meta)
    filename = '-'.join(f.result() for f in (show_slug, ep_slug) if f) or args.filename
    save_note(note, args, 'transcripts', filename, source_url=url)


GOOGLEBOT_UA = 'Googlebot/2.1 (+http://www.google.com/bot.html)'
# Snapshot URL prefix before the original URL (Wayback Machine, Arquivo.pt)
_ARCHIVE_PREFIX = re.compile(r'https?://(?:web\.archive\.org/web|arquivo\.pt/(?:wayback|noFrame/replay))/\d+(?:[a-z]{2}_)?/')

_ERROR_TITLE = re.compile(
    r"^\s*(?:error\s*)?404\b|\b404\s*(?:error|not found)|\berror\s*404\b|^\s*not found\b|\bno longer available\b|"
    r"\b(?:page|file|document)\s+(?:not found|not available|unavailable|(?:does not|doesn['’]t) exist|"
    r"(?:could not|cannot|can['’]t) be found|(?:has been|was) (?:moved|removed|retired|deleted))", re.I)


# Block pages (bot or IP refused, fake Googlebot detected); only looked for at the top of short pages
_BLOCKED_PAGE = re.compile('|'.join([
    r'\baccess\b.{0,60}\b(?:denied|blocked|refused)\b',                  # English
    r'\b(?:you|your (?:ip|request|access))\b.{0,30}\b(?:been|was|is) blocked\b',
    r'\b403\b.{0,20}\bforbidden\b',
    r'\buser.?agent\b.{0,80}\bgooglebot\b',
    r'\btoegang\b.{0,80}\b(?:geweigerd|geblokkeerd)\b',                 # Dutch
    r'\bzugriff\b.{0,80}\b(?:verweigert|gesperrt|blockiert)\b',         # German
    r'\bacc[eè]s\b.{0,60}\b(?:refus[ée]|interdit|bloqu[ée])\b',         # French
    r'\bacceso\b.{0,60}\b(?:denegado|bloqueado|prohibido)\b',           # Spanish
    r'\baccesso\b.{0,60}\b(?:negato|bloccato|vietato)\b',               # Italian
    r'\bacesso\b.{0,60}\b(?:negado|bloqueado|proibido)\b',              # Portuguese
    r'\b(?:åtkomst|adgang|tilgang)\b.{0,60}\b(?:nekad|nægtet|nektet|blockerad|blokeret|blokkert)\b',  # Scandinavian
    r'\bdost[eę]p\b.{0,60}\b(?:zabroniony|zablokowany|odmówiony)\b|\bodmowa dost[eę]pu\b',  # Polish
    r'\berişim\b.{0,60}\b(?:engellendi|reddedildi)\b',                  # Turkish
    r'\bдоступ\b.{0,60}\b(?:запрещ[её]н|заблокирован|ограничен)',       # Russian
    r'גישה.{0,60}(?:נחסמה|נדחתה|נחסם|אסורה|חסומה)',                      # Hebrew
    r'الوصول.{0,30}(?:مرفوض|محظور)|رفض الوصول|تم حظر',                   # Arabic
    r'アクセス.{0,20}(?:拒否|制限|禁止)',                                   # Japanese
    r'(?:访问|訪問|存取).{0,10}(?:拒绝|拒絕|禁止|被封)|(?:拒绝|拒絕|禁止)(?:访问|訪問|存取)',  # Chinese
    r'(?:접근|액세스).{0,10}(?:거부|차단)',                                   # Korean
    r'\bдоступ\w*.{0,60}(?:заборонено|заблоковано|відмовлено)',          # Ukrainian
    r'άρνηση πρόσβασης|πρόσβαση.{0,40}(?:απορρίφθηκε|απαγορεύεται|αποκλείστηκε)',  # Greek
    r'\bp[řr][íi]stup\b.{0,40}\b(?:odepřen|zablokován|zakázán|zamietnutý|odmietnutý|zablokovaný)\b',  # Czech, Slovak
    r'\bacces(?:ul)?\b.{0,40}\b(?:interzis|refuzat|blocat)\b',           # Romanian
    r'\bhozzáférés\b.{0,40}\b(?:megtagadva|letiltva)\b',                 # Hungarian
    r'\b(?:pääsy|käyttö)\b.{0,40}\b(?:estetty|evätty|kielletty)\b',      # Finnish
    r'\bakses\b.{0,40}\b(?:ditolak|diblokir|disekat|dinafikan)\b',       # Indonesian, Malay
    r'\btinanggihan ang (?:pag-)?access\b',                              # Tagalog
    r'\bufikiaji\b.{0,40}\b(?:umekataliwa|umezuiwa|umekatazwa)\b',       # Swahili
    r'truy cập.{0,30}(?:bị từ chối|bị chặn)',                            # Vietnamese
    r'เข้าถึง.{0,20}(?:ปฏิเสธ|ถูกบล็อก)|ปฏิเสธการเข้าถึง',                       # Thai
    r'(?:पहुँच|पहुंच|एक्सेस|प्रवेश).{0,20}(?:अस्वीकृत|अस्वीकार|निषेध|अवरुद्ध)',            # Hindi
    r'(?:অ্যাক্সেস|প্রবেশ).{0,20}(?:অস্বীকৃত|অস্বীকার|নিষিদ্ধ|অবরুদ্ধ)',                 # Bengali
    r'رسائی.{0,20}(?:انکار|ممنوع|مسدود)',                                  # Urdu
    r'دسترسی.{0,20}(?:رد شد|ممنوع|مسدود)',                                 # Persian
]), re.I | re.S)
BLOCKED_PAGE_WORDS = 600
PREVIEW_SHARE = 0.6   # below this share of the article's stated length, a page is only a preview


def usable(d):
    """A fetch result worth keeping: enough words, not an error page served with a normal status
    (title "Page Not Found", "Page Not Available", ...) and not a short block page ("access denied",
    fake Googlebot refused), which the next method may get past."""
    if not d or d.get('wordCount', 0) <= MIN_WORDS or _ERROR_TITLE.search(d.get('title') or ''):
        return False
    head = (d.get('title') or '') + '\n' + (d.get('content') or '')[:1500]
    return not (d.get('wordCount', 0) < BLOCKED_PAGE_WORDS and _BLOCKED_PAGE.search(head)) and not is_preview(d)


def is_preview(d):
    """Only the start of a paywalled article: under PREVIEW_SHARE of the length the page states.
    The stated length is approximate (a full article parses 10–20% longer) and often missing."""
    stated = d.get('declaredWords') or declared_words(d)
    return bool(stated) and d.get('wordCount', 0) < PREVIEW_SHARE * stated


# ─── Archived copies given as the link ────────────────────────────────────────

_ARCHIVED = [
    ('wayback',    re.compile(r'https?://web\.archive\.org/web/(\d{1,14})(?:[a-z]{2}_)?/(.+)')),
    ('archive-is', re.compile(r'https?://archive\.(?:is|ph|today|li|vn|md|fo)/(\d{8,14}|\d{4}\.\d\d\.\d\d-\d{6}|newest|oldest)/(.+)')),
    ('archive-is', re.compile(r'https?://archive\.(?:is|ph|today|li|vn|md|fo)/([A-Za-z0-9]{4,6})()$')),
    ('arquivo',    re.compile(r'https?://arquivo\.pt/(?:wayback|noFrame/replay)/(\d{1,14})(?:[a-z]{2}_)?/(.+)')),
]
WAYBACK_TRIES = 4        # tries per Wayback request when it is offline or returns nothing
WAYBACK_RETRY_WAIT = 15  # seconds between those tries


def archived_link(url):
    """(archive, timestamp or id, original URL) when url is a copy in a web archive, else None.
    The original is '' for archive.today's short links (archive.ph/AbCdE)."""
    for name, pattern in _ARCHIVED:
        m = pattern.match(url)
        if m:
            return name, m.group(1), re.sub(r'^(https?):/+', r'\1://', m.group(2))
    return None


def wayback_get(url, max_time=60):
    """Body of a Wayback Machine URL as bytes (gzip undone), retried while the archive is
    'Temporarily Offline' or answers with nothing. None if it stays down."""
    for attempt in range(WAYBACK_TRIES):
        if attempt:
            print(f'Wayback Machine not answering, trying again in {WAYBACK_RETRY_WAIT} s '
                  f'({attempt + 1}/{WAYBACK_TRIES})...', file=sys.stderr, flush=True)
            time.sleep(WAYBACK_RETRY_WAIT)
        try:
            body = curl(url, max_time=max_time).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if body[:2] == b'\x1f\x8b':                     # stored still compressed
            try:
                body = gzip.decompress(body)
            except (OSError, EOFError):
                continue
        if why := next((why for sign, why, _ in _BLOCK_PAGES if sign.search(body[:30000])), None):
            print(f'{why[0].upper()}{why[1:]}: {url}', file=sys.stderr)
            return None
        if body.strip() and not re.search(rb'<title>[^<]*Temporarily Offline', body[:5000], re.I):
            return body
    print(f'The Wayback Machine stayed unavailable for {url}', file=sys.stderr)
    return None


def wayback_cdx(url, *params, max_time=60):
    """Rows of a CDX query (timestamp, original, ...) as lists, without the header row."""
    query = urlencode([('url', url), ('output', 'json'), ('filter', 'statuscode:200')]
                      + [tuple(p.split('=', 1)) for p in params])
    body = wayback_get(f'https://web.archive.org/cdx/search/cdx?{query}', max_time=max_time)
    try:
        return json.loads(body)[1:] if body else []
    except ValueError:
        return []


def wayback_closest(url, ts, *params):
    """(timestamp, original) of the capture of url closest to ts, or None. Each archived file has
    its own capture time; asking for it under another page's timestamp returns nothing."""
    rows = wayback_cdx(url, 'fl=timestamp,original', f'closest={ts}', 'sort=closest', 'limit=1', *params)
    return tuple(rows[0][:2]) if rows else None


def _site_domain(netloc):
    return '.'.join(netloc.lower().split(':')[0].split('.')[-2:])


def _json_text(data):
    """(title, text, dates) from a CMS-style JSON reply: string fields with prose or HTML become
    markdown, fields named like createdAt/updated_at/publishedDate are kept as dates."""
    title, parts, dates = '', [], {}
    def walk(v, key=''):
        nonlocal title
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, key)
        elif isinstance(v, str):
            low = key.lower()
            if re.fullmatch(r'(created|updated|modified|published)(_?at|_?date|_?on)?', low):
                dates.setdefault(re.sub(r'[_]?(at|date|on)$', '', low), v)
            elif low in ('title', 'name', 'heading') and not title and len(v) < 200:
                title = v
            elif len(v) > 40 and (' ' in v or '<' in v) and not re.match(r'https?://\S+$', v):
                parts.append(html_to_markdown(v) if re.search(r'<[a-z][^>]*>', v, re.I) else v)
    walk(data)
    return title, '\n\n'.join(dict.fromkeys(p.strip() for p in parts if p.strip())), dates


def wayback_js_page(original, ts, page_html):
    """Text of a JavaScript-rendered page from the archive: the page's own scripts (each at its
    own capture time) name the content API's host; a capture of that API whose URL holds the
    page's path is read as JSON. A parsed page dict, or {}."""
    slug = urlparse(original).path.strip('/').split('/')[-1]
    if not slug:
        return {}
    site = _site_domain(urlparse(original).netloc)
    html_str = page_html.decode('utf-8', errors='replace')
    scripts = [urljoin(original, s) for s in re.findall(r'<script[^>]+src=["\']([^"\']+)', html_str, re.I)]
    scripts = [re.sub(r'^https?://web\.archive\.org/web/\d+[a-z_]*/', '', s) for s in scripts]
    scripts = [s for s in dict.fromkeys(scripts) if _site_domain(urlparse(s).netloc) == site][:6]
    hosts = {urlparse(original).netloc}
    for script in scripts:
        hit = wayback_closest(script, ts)
        body = hit and wayback_get(f'https://web.archive.org/web/{hit[0]}id_/{hit[1]}')
        if body:
            hosts |= {h for h in re.findall(r'https?://([a-z0-9.-]+\.[a-z]{2,})', body.decode('utf-8', 'replace'), re.I)
                      if _site_domain(h) == site}
    print(f'JavaScript page: looking for archived content from {", ".join(sorted(hosts))}', file=sys.stderr)
    found = []
    for host in sorted(hosts):
        found += [r for r in wayback_cdx(f'{host}/', 'matchType=prefix', 'fl=timestamp,original,mimetype',
                                         f'filter=original:.*[/=]{re.escape(slug)}([/?&#].*)?$', 'collapse=digest',
                                         'limit=200', max_time=90)
                  if r[1].rstrip('/') != original.rstrip('/') and 'html' not in r[2]]
    for stamp, api_url, _ in sorted(found, key=lambda r: abs(int(r[0][:14].ljust(14, '0')) - int(ts.ljust(14, '0')))):
        body = wayback_get(f'https://web.archive.org/web/{stamp}id_/{api_url}')
        try:
            title, text, dates = _json_text(json.loads(body)) if body else ('', '', {})
        except ValueError:
            continue
        if len(text.split()) > MIN_WORDS:
            when = f'{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}'
            note = (f'> [!note] Archived content API\n> The archived page is a JavaScript shell; this text is '
                    f'from [{api_url}](https://web.archive.org/web/{stamp}/{api_url}), captured {when}.')
            return {'content': f'{note}\n\n{text}', 'wordCount': len(text.split()), 'title': title,
                    'site': re.sub(r'^www\.', '', urlparse(original).netloc), 'author': '',
                    'published': dates.get('published') or dates.get('created', ''),
                    'updated': dates.get('updated') or dates.get('modified', '')}
    return {}


def fetch_archived(url, kind, stamp, original):
    """An archive copy given as the link: read from that archive only, never archived again.
    Wayback: the capture closest to the link's date (a short date like 20201031 is fine), read
    raw; a JavaScript shell falls back to wayback_js_page. Returns (d, method)."""
    if kind in ('archive-is', 'arquivo'):
        got = curl_get(re.sub(r'(/\d{14})[a-z_]*/', r'\1id_/', url, count=1) if kind == 'arquivo' else url)
        if not got or blocked(got):
            return {}, kind
        return _with_archive(parse_page(got_text(got), url, original or url), url), kind
    hit = wayback_closest(original, stamp)
    if not hit:
        print(f'No Wayback capture of {original} found.', file=sys.stderr)
        return {}, kind
    ts, archived = hit
    if ts[:len(stamp)] != stamp:
        print(f'Closest capture: {ts[:4]}-{ts[4:6]}-{ts[6:8]}', file=sys.stderr)
    snapshot = f'https://web.archive.org/web/{ts}/{archived}'
    body = wayback_get(f'https://web.archive.org/web/{ts}id_/{archived}')
    if not body:
        return {}, kind
    d = parse_page(body.decode('utf-8', errors='replace'), snapshot, original)
    if not usable(d):
        d = wayback_js_page(original, ts, body) or d
    return _with_archive(d, snapshot), kind


_REFRESH = re.compile(r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\']\s*0\s*[;,]\s*url\s*=\s*([^"\'>]+)', re.I)
_REFRESH_SEEN = set()


def fetch_article(url, only=None):
    """The link read through the ladder (only: just those steps). The first answer that gets
    through decides: a PDF is handed on as one; a redirect stub page (<meta http-equiv="refresh">,
    static sites' moved pages; each URL followed once) or a scholarly page (citation meta tags)
    is followed; a page is read from its own .md source when it has one, else parsed. A page
    counts when usable(); a site with a bpc rule may give only a preview, so the length a page
    states carries over to later steps, whose copies (archived previews) often don't state it.
    When every step gives only a preview, the longest is returned with a warning.
    Returns (d, used_method, target): d is {'pdf': True} for a PDF (its Got waits in
    _FETCHED_PDF); target is the page, paper or PDF to continue with, else None."""
    previews, stated, first = [], 0, []
    _REFRESH_SEEN.add(url)

    def take(got):
        nonlocal stated
        method, live = got['via'], not got['archive_url']
        if is_pdf(got):
            _FETCHED_PDF[url] = got
            return {'pdf': True}, method, None
        page = got_text(got)
        if live and not first:   # the live page's own redirects and sources, checked once
            first.append(1)
            m = _REFRESH.search(page[:65536])
            target = m and urljoin(got['url'], html.unescape(m.group(1).strip()))
            if target and target not in _REFRESH_SEEN:
                return {}, None, target
            candidate = md_source(url, got)
            if usable(candidate):
                return candidate, method, None
        candidate = parse_page(page, got['url'] if live else got['archive_url'], url)
        if live and ENABLE_PAPER:   # repositories, preprint servers, ...: continue as the paper or its PDF
            target = academic_target(candidate.get('metaTags'), url)
            if target and target != url:
                return {}, None, target
        if candidate:
            candidate['declaredWords'] = stated = max(stated, candidate.get('declaredWords')
                                                      or declared_words(candidate, page))
        if usable(candidate):
            return _with_archive(candidate, got['archive_url']) if got['archive_url'] else candidate, method, None
        previews.append((_with_archive(candidate, got['archive_url']) if got['archive_url'] else candidate, method))
        return None

    found = ladder(url, take, only=only, load=True)
    if found:
        return found

    preview, method = max(((d, m) for d, m in previews if d and is_preview(d) and
                           d.get('wordCount', 0) > MIN_WORDS), key=lambda p: p[0]['wordCount'], default=({}, None))
    if preview:
        print(f'WARNING: only a preview of this paywalled article was found ({preview["wordCount"]} of about '
              f'{preview.get("declaredWords") or declared_words(preview)} words, via {method}).\n'
              f'For the full text, visit this URL, solve the captcha, and run defuddle again:\n'
              f'https://archive.is/?url={quote(url, safe=":/?")}', file=sys.stderr)
        return preview, method, None
    if not only:
        print(f'No usable copy found: the page appears JS-rendered or shows an error or block page, and no archive\n'
              f'snapshot could be retrieved.\n{refused_message(url)}', end='', file=sys.stderr)
        open_for_user(url)
    return {}, None, None


_SAVED_PAGE = ('.html', '.htm', '.xhtml', '.webarchive')


def read_saved_page(path):
    """(HTML, address it was saved from or '') of a page the user saved: Safari's .webarchive (its
    main resource), else an HTML file with Chrome's 'saved from url' comment or the page's
    canonical or og:url tag."""
    if path.lower().endswith('.webarchive'):
        with open(path, 'rb') as f:
            main = plistlib.load(f).get('WebMainResource', {})
        try:
            page = main.get('WebResourceData', b'').decode(main.get('WebResourceTextEncodingName') or 'utf-8', errors='replace')
        except LookupError:
            page = main.get('WebResourceData', b'').decode('utf-8', errors='replace')
        return page, main.get('WebResourceURL', '')
    with open(path, 'rb') as f:
        got = _got(200, '', {}, f.read())
    page = got_text(got)
    m = re.search(r'<!-- saved from url=\(\d+\)(\S+?) ?-->', page[:2000]) or \
        re.search(r'<link\b[^>]*rel=["\']canonical["\'][^>]*href=["\']([^"\']+)', page, re.I) or \
        re.search(r'<link\b[^>]*href=["\']([^"\']+)["\'][^>]*rel=["\']canonical', page, re.I) or \
        re.search(r'<meta\b[^>]*property=["\']og:url["\'][^>]*content=["\']([^"\']+)', page, re.I)
    url = html.unescape(m.group(1)) if m else ''
    return page, url if url.startswith(('http://', 'https://')) and '//localhost' not in url else ''


def saved_page_files(path, page, base):
    """{url: bytes} of the files a saved page holds besides its HTML: a .webarchive's subresources,
    or the files of a page saved with them (Chrome's 'Webpage, Complete': <name>_files/), each
    under the URL the page's own links resolve to from base."""
    if path.lower().endswith('.webarchive'):
        with open(path, 'rb') as f:
            archive = plistlib.load(f)
        return {r['WebResourceURL']: r.get('WebResourceData', b'') for r in archive.get('WebSubresources', [])
                if r.get('WebResourceURL')}
    files, folder = {}, os.path.dirname(path)
    for refs in re.findall(r'(?:src|href|srcset)=["\']([^"\']+)["\']', page, re.I):
        for ref in (part.strip().split(' ')[0] for part in html.unescape(refs).split(',')):
            local = os.path.normpath(os.path.join(folder, unquote(ref.split('?')[0].split('#')[0])))
            if ref and not re.match(r'[a-z][\w+.-]*:', ref, re.I) and os.path.isfile(local):
                with open(local, 'rb') as f:
                    files[urljoin(base, ref)] = f.read()
    return files


def save_saved_page(path, args):
    """A page the user saved in their browser → docs/, as if read from its link (--source, else the
    address in the file), with the images it holds."""
    page, found = read_saved_page(path)
    url = args.source or found
    if not url:
        print('The saved page names no address: pass its link with --source <url>.', file=sys.stderr)
    base = url or 'file://' + quote(path)
    d = parse_page(page, base)
    if not usable(d):
        print(f'No usable text in {path}', file=sys.stderr)
        return
    save_web(url or path, args, d, 'saved', copies=saved_page_files(path, page, base))


def retry_images(path):
    """--retry-images: get the images a saved note still links to on the web once more (after the
    user opened the page in Safari, from its cache), into its img/ after the ones it has."""
    path = os.path.abspath(os.path.expanduser(path))
    with open(path, encoding='utf-8') as f:
        note = f.read()
    m = re.search(r'^url:\n((?:  - [^\n]+\n)+)', note[:4000], re.M)
    urls = [u.strip('"') for u in re.findall(r'  - (.+)', m.group(1))] if m else []
    url = next((u for u in urls if not _ARCHIVE_HOST.match(u)), urls[0] if urls else None)
    folder, base = os.path.split(path)
    base = os.path.splitext(base)[0]
    numbers = [int(n) for n in re.findall(rf'^{re.escape(base)}-(\d+)\.', '\n'.join(
        os.listdir(os.path.join(folder, 'img')) if os.path.isdir(os.path.join(folder, 'img')) else []), re.M)]
    online = lambda text: len(set(re.findall(r'!\[[^\]]*\]\((https?://[^)\s]+)', text)))
    before = online(note)
    note = download_images(note, folder, base, source_url=url, number_from=max(numbers, default=0) + 1)
    if online(note) < before:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(note)
    print(f'Saved {before - online(note)} of {before} images that were still online, in {os.path.join(folder, "img")}')


def save_web(url, args, d, used_method, copies=None):
    """Web pages and YouTube videos → docs/ or transcripts/. copies: {url: bytes} of the page's
    images that are already here (a saved page's)."""
    youtube = ENABLE_YOUTUBE and is_youtube(url)
    if read_only(args):
        if args.download:
            print('--download only works when saving (--project/--category) — skipped.', file=sys.stderr)
        if youtube:
            present_youtube(d, url)
        else:
            print(d.get('content', ''), end='')
        return

    # Don't save an empty note
    if d.get('wordCount', 0) <= MIN_WORDS and not youtube:
        print('No content retrieved — skipping save.', file=sys.stderr)
        return

    title = d.get('title', '') or title_from_content(d.get('content', ''))
    slug = None if args.filename else in_background(generate_filename, title)
    if youtube:
        note = build_youtube(d, url, args.project, args.created)
    else:
        note = build_article(d, url, args.project, args.created, method=used_method)
    filename = slug.result() if slug else args.filename

    def finish(note, save_dir, filename):
        if not (args.download and youtube):
            return note
        local = download_youtube(url, save_dir, filename, args.video_quality, args.audio_quality)
        if not local:
            print('WARNING: download failed after 2 attempts — nothing saved locally; '
                  'the note keeps the YouTube embed.', file=sys.stderr)
            return note
        # Swap the YouTube embed for the local file; the URL stays in the frontmatter
        return re.sub(r'^!\[\]\(https://youtu\.be/[^)]+\)$', f'![]({local})', note, count=1, flags=re.M)

    save_note(note, args, 'transcripts' if is_youtube(url) else 'docs', filename, source_url=url, finish=finish,
              copies=copies)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = parse_args(argv)
    if args.retry_images:
        for path in args.urls:
            retry_images(path)
        return
    if args.project and not args.category:   # an existing project folder saves under its category
        args.category = project_category(args.project)
    if len(args.urls) > 1:
        if os.environ.get('DEFUDDLE_BATCH_CHILD'):   # never a batch inside a batch: that multiplies
            sys.exit(f'Error: a batch link was given {len(args.urls)} links: {" ".join(args.urls)}')
        sys.exit(run_batch(args.urls, argv, args.per_link))
    global _RAW_URL
    raw_url = _RAW_URL = args.urls[0]

    _is_special = (
        os.path.isabs(raw_url) or
        (ENABLE_PAPER   and is_paper_url(raw_url)) or
        (ENABLE_PODCAST and is_apple_podcast(raw_url)) or
        (ENABLE_YOUTUBE and is_youtube(raw_url))
    )
    url = raw_url if _is_special else clean_url(raw_url)

    academia_doi = None
    if is_academia_url(url):
        url, academia_doi = route_academia(url, args)
        if not url:
            return
    url = paper_url(url, raw_url)
    if not url:
        return

    if ENABLE_PAPER and is_paper_url(url):
        return save_paper(url, args, academia_doi)   # takes its slot once it has the paper
    _processing_slot()
    if os.path.isabs(url) and url.lower().endswith(_SAVED_PAGE):
        return save_saved_page(url, args)
    if os.path.isabs(url) and is_pdf_url(url):
        return save_pdf(url, args)
    if ENABLE_PODCAST and is_apple_podcast(url):
        return save_podcast(url, args)

    # YouTube: defuddle's page parse plus yt-dlp, no archive cascade. A video without subtitles
    # has only a few words but isn't JS-rendered, and archives don't have its transcript either
    if ENABLE_YOUTUBE and is_youtube(url):
        d, used_method = fetch_youtube(url), 'native-page'
        if not d:
            print('Could not read this video (defuddle and yt-dlp both failed).', file=sys.stderr)
            return
    elif archived := archived_link(url):
        d, used_method = fetch_archived(url, *archived)
        if not usable(d):
            print(f'No usable text in this archived copy: {url}', file=sys.stderr)
            return
        return save_web(archived[2] or url, args, d, used_method)
    elif args.method:
        d, used_method = fetch_for_method(url, args.method)
    else:
        d, used_method, target = fetch_article(url)
        if target:
            kind = ('DOI ' + target.split('doi.org/', 1)[1] if 'doi.org/' in target else
                    'its PDF' if target in _PDF_URLS else None)
            print(f'Scholarly page detected — using {kind}...' if kind else f'Page redirects to {target} — following...',
                  file=sys.stderr)
            return main([target if a == raw_url else a for a in argv])
    if d.get('pdf'):   # the link gave a PDF, whatever its address looks like
        return save_pdf(url, args)
    save_web(url, args, d, used_method)

if __name__ == '__main__':
    main()

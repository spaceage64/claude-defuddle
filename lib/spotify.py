"""Spotify episodes: the transcript the logged-in web player shows, saved from the user's browser."""

import base64, html, json, os, re, sys
from lib import jobs, llm, notes, vault, yt
from lib.web import compiled, handoff, http


_EPISODE = re.compile(r'https?://open\.spotify\.com/(?:intl-[\w-]+/)?episode/([A-Za-z0-9]{22})')


def is_spotify_episode(url):
    return bool(url and _EPISODE.match(url))


def episode_url(url):
    """The episode's plain link, without the language part and the tracking parameters."""
    return f'https://open.spotify.com/episode/{_EPISODE.match(url).group(1)}'


def _description_md(text):
    """The episode's HTML description as Markdown: paragraphs, lists, links."""
    text = re.sub(r'\s*<br\s*/?>\s*', '\n', text)
    text = re.sub(r'<a\b[^>]*href="([^"]*)"[^>]*>(.*?)</a>', lambda m: f'[{m.group(2)}]({html.unescape(m.group(1))})',
                  text, flags=re.S)

    def items(m):
        mark = iter(f'{n}.' for n in range(1, 1000)) if m.group(1) == 'ol' else None
        lis = re.findall(r'<li\b[^>]*>(.*?)</li>', m.group(2), re.S)
        return '\n\n' + '\n'.join(f'{next(mark) if mark else "-"} {li.strip()}' for li in lis) + '\n\n'

    text = re.sub(r'<(ol|ul)\b[^>]*>(.*?)</\1>', items, text, flags=re.S)
    text = re.sub(r'</?p\b[^>]*>', '\n\n', text)
    text = html.unescape(re.sub(r'<[^>]+>', '', text)).replace('\xa0', ' ')
    text = '\n'.join(line.strip() for line in text.split('\n'))
    return re.sub(r'\n{3,}', '\n\n', text).strip()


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
        'description': _description_md(ep.get('htmlDescription') or '') or ep.get('description') or '',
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


def build_spotify(url, created, turns, meta):
    """An Obsidian note for a Spotify episode from its transcript and its details."""
    title, show = meta.get('title', ''), meta.get('show', '')
    author = meta.get('publisher', '') or show
    desc = yt.strip_timecode_lines(meta.get('description', ''))
    duration = yt.fmt_tc(meta['duration']) if meta.get('duration') else ''
    transcript_body = transcript_md(turns)
    words = sum(len(line.split()) for _, lines in turns for line in lines)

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


def save_spotify_page(path, page, url, args):
    """A Spotify episode page the user saved with its transcript open → transcripts/."""
    if (program := compiled.program()) and (answer := compiled.call(
            program, 'spotify', path=path, page=page, url=url, category=args.category, project=args.project,
            created=args.created, filename=args.filename, read_only=notes.read_only(args))):
        print(answer['stdout'], end='')   # defuddle-web: the same, in Rust
        return
    turns = parse_transcript(page)
    if not turns:
        print(f'{path} doesn\'t hold the episode\'s transcript: open its Transcript tab in Spotify\'s '
              f'web player (logged in) before saving the page.', file=sys.stderr)
        return
    url = episode_url(url)
    if notes.read_only(args):
        print(transcript_md(turns))
        return
    meta = episode_details(url)
    show, title = meta.get('show', ''), meta.get('title', '')
    cleaned_title = ' '.join(w for w in title.split() if not re.search(r'\d', w)).strip()
    show_slug = jobs.in_background(vault.generate_filename, show, max_words=2) if show and not args.filename else None
    ep_slug = None if args.filename else jobs.in_background(vault.generate_filename, cleaned_title or title)
    note = build_spotify(url, args.created, turns, meta)
    filename = '-'.join(f.result() for f in (show_slug, ep_slug) if f) or args.filename
    notes.save_note(note, args, 'transcripts', filename, source_url=url)


def save_spotify(url, args):
    """A Spotify episode link: Spotify shows its transcript only in the logged-in web player, so it
    opens in the user's browser; once they open the Transcript tab and save the page to Downloads,
    defuddle goes on with that file."""
    url = episode_url(url)
    if os.environ.get('DEFUDDLE_RERUN'):
        print('The saved page can\'t be read either.', file=sys.stderr)
        return
    import webbrowser
    before = handoff._site_tabs(url)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    home, folder = os.path.expanduser('~'), vault.downloads_dir()
    shown = '~' + folder[len(home):] if folder.startswith(home + os.sep) else folder
    print(f'Opened in your browser: {url}\n'
          f'Spotify shows an episode\'s transcript only in its web player, logged in. Open the episode\'s '
          f'Transcript tab, then save the page to {shown} '
          + ('(Safari: File > Save As, Web Archive).\n' if sys.platform == 'darwin' else
             '(Save Page As, Webpage Complete).\n')
          + 'Waiting for it; closing its tab ends the wait.', file=sys.stderr, flush=True)
    handoff.wait_in_browser(url, folder, before, cache=False)

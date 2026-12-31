"""YouTube videos: transcripts, chapters and downloads."""

import glob, html, json, os, re, shlex, subprocess, sys, tempfile
from lib import files, llm, notes
from lib.web import compiled, parse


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
    if (program := compiled.program()) and (answer := compiled.call(program, 'youtube', url=url)):
        return answer['page']   # defuddle-web: the same, in Rust
    d = parse.fetch_defuddle(url)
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
    if (program := compiled.program()) and (answer := compiled.call(program, 'youtube-print', page=d, url=url)):
        print(answer['text'])   # defuddle-web: the same, in Rust
        return
    info      = yt_info(url)
    title     = notes.strip_title_suffix(d.get('title', ''))
    meta_line = ' · '.join(x for x in (d.get('author', ''), yt_duration(info)) if x)
    desc      = strip_timecode_lines(info.get('description') or d.get('description', ''))
    transcript_body, _ = youtube_transcript(d.get('content', ''), url, youtube_id(url),
                                            info.get('chapters') or [])
    if not transcript_body:
        print('No subtitles available for this video — showing its title and description only.',
              file=sys.stderr)
    parts = [f'# {notes.md_title(title)}', meta_line, '## Description', desc.strip(),
             '## Transcript', transcript_body or NO_SUBTITLES]
    print('\n\n'.join(p for p in parts if p))


def fetch_vtt(url, vid_id, breaks=()):
    """Fetch VTT transcript via yt-dlp, preferring manual captions over auto-generated.
    Returns parsed transcript_body string or None."""
    vtt_path = os.path.join(tempfile.gettempdir(), f'yt_{vid_id}.en.vtt')
    try:
        # Try manual captions first (better quality)
        subprocess.run(
            ['yt-dlp', '--write-sub', '--skip-download', '--sub-format', 'vtt',
             '--sub-langs', 'en', '-o', os.path.join(tempfile.gettempdir(), f'yt_{vid_id}'), url],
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
             '--sub-langs', 'en', '-o', os.path.join(tempfile.gettempdir(), f'yt_{vid_id}'), url],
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
        for f in sorted(glob.glob(os.path.join(tempfile.gettempdir(), f'yt_{vid_id}.*'))):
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
    nums = [int(m.group(1)) for f in files.listdir(out_dir)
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
        if not files.listdir(out_dir):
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


def build_youtube(d, url, project, created):
    title     = notes.strip_title_suffix(d.get('title', ''))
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
    ai_desc, ai_summary, ai_tags, ai_chapters = llm.ai_enrich(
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
    transcript_body = notes.link_safe_headings(transcript_body)
    contents = notes.build_index(transcript_body) or '[Chapters to be added]'
    contents_section = notes._toc_section(contents) + '\n\n' if transcript_body else ''

    fm_description = ai_desc if ai_desc else '[Description to be added]'
    fm = notes.build_frontmatter(created, all_tags, [
        notes.frontmatter_field('title', title),
        f'description: {notes.yaml_str(fm_description)}',
        notes.frontmatter_url(short_url),
        notes.frontmatter_field('channel', author),
        notes.frontmatter_field('published', published),
        notes.frontmatter_field('site', site),
        notes.frontmatter_field('duration', duration),
        notes.frontmatter_field('words', words, quote=False) if words else None,
        notes.method_field('youtube'),
    ])
    summary = ai_summary if ai_summary else '[Summary to be added]'

    return f"""{fm}

---

# {notes.md_title(title)}

## Summary

{summary}

## Description

![]({short_url})

{desc}

{contents_section}## Transcript

{transcript_body or NO_SUBTITLES}
"""

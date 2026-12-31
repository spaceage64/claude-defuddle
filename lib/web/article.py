"""A web page from link to note."""

import html, re, sys
from urllib.parse import quote, urljoin
from lib.config import ENABLE_PAPER, ENABLE_YOUTUBE, MIN_WORDS
from lib import jobs, llm, notes, paper_meta, state, vault, yt
from lib.web import archives, checks, compiled, handoff, ladder, parse


def build_article(d, url, project, created, method=None):
    title     = notes.clean_heading_text(notes.strip_title_suffix(d.get('title', '') or notes.title_from_content(d.get('content', ''))))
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
    ai_desc, ai_summary, ai_tags, _ = llm.ai_enrich(title, author, content)

    # Build index from article headings
    content = notes.link_safe_headings(content)
    index = notes.build_index(content)

    fm_description = ai_desc if ai_desc else '[Description to be added]'
    fm = notes.build_frontmatter(created, ai_tags, [
        notes.frontmatter_field('title', title),
        f'description: {notes.yaml_str(fm_description)}',
        notes.frontmatter_url(url, d.get('archive_url')),   # archived copy as a second source
        *([f'author:\n  - {notes.yaml_str(author)}'] if author else []),
        notes.frontmatter_field('published', published),
        notes.frontmatter_field('updated', d.get('updated')),   # e.g. a CMS's updatedAt (archived content API)
        notes.frontmatter_field('site', site),
        notes.frontmatter_field('words', words, quote=False) if words else None,
        notes.method_field(method),
    ])
    summary = ai_summary if ai_summary else '[Summary to be added]'

    index_section = ('\n' + notes._toc_section(index, 'Index') + '\n') if index else '\n---\n'

    return f"""{fm}

---

# {notes.md_title(title)}

## Summary

{summary}
{index_section}
{content}
"""


_REFRESH = re.compile(r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]+content=["\']\s*0\s*[;,]\s*url\s*=\s*([^"\'>]+)', re.I)


def fetch_article(url, only=None):
    """The link read through the ladder (only: just those steps). The first answer that gets
    through decides: a PDF is handed on as one; a redirect stub page (<meta http-equiv="refresh">,
    static sites' moved pages; each URL followed once) or a scholarly page (citation meta tags)
    is followed; a page is read from its own .md source when it has one, else parsed. A page
    counts when usable(); a site with a bpc rule may give only a preview, so the length a page
    states carries over to later steps, whose copies (archived previews) often don't state it.
    When every step gives only a preview, the longest is returned with a warning. defuddle-web
    does all this instead when it is installed (compiled.py).
    Returns (d, used_method, target): d is {'pdf': True} for a PDF (its Got waits in
    state.fetched_pdf); target is the page, paper or PDF to continue with, else None."""
    if (path := compiled.program()) and (found := compiled.fetch_article(path, url, only)) is not None:
        return found
    previews, stated, first = [], 0, []
    state.refresh_seen.add(url)

    def take(got):
        nonlocal stated
        method, live = got.via, not got.archive_url
        if got.is_pdf():
            state.fetched_pdf[url] = got
            return {'pdf': True}, method, None
        page = got.text()
        if live and not first:   # the live page's own redirects and sources, checked once
            first.append(1)
            m = _REFRESH.search(page[:65536])
            target = m and urljoin(got.url, html.unescape(m.group(1).strip()))
            if target and target not in state.refresh_seen:
                return {}, None, target
            candidate = parse.md_source(url, got)
            if checks.usable(candidate):
                return candidate, method, None
        candidate = parse.parse_page(page, got.url if live else got.archive_url, url)
        if live and ENABLE_PAPER:   # repositories, preprint servers, ...: continue as the paper or its PDF
            target = paper_meta.academic_target(candidate.get('metaTags'), url)
            if target and target != url:
                return {}, None, target
        if candidate:
            candidate['declaredWords'] = stated = max(stated, candidate.get('declaredWords')
                                                      or checks.declared_words(candidate, page))
        if checks.usable(candidate):
            return archives._with_archive(candidate, got.archive_url), method, None
        previews.append((archives._with_archive(candidate, got.archive_url), method))
        return None

    found = ladder.ladder(url, take, only=only, load=True)
    if found:
        return found

    preview, method = max(((d, m) for d, m in previews if d and checks.is_preview(d) and
                           d.get('wordCount', 0) > MIN_WORDS), key=lambda p: p[0]['wordCount'], default=({}, None))
    if preview:
        print(f'WARNING: only a preview of this paywalled article was found ({preview["wordCount"]} of about '
              f'{preview.get("declaredWords") or checks.declared_words(preview)} words, via {method}).\n'
              f'For the full text, visit this URL, solve the captcha, and run defuddle again:\n'
              f'https://archive.is/?url={quote(url, safe=":/?")}', file=sys.stderr)
        return preview, method, None
    if not only:
        print(f'No usable copy found: the page appears JS-rendered or shows an error or block page, and no archive\n'
              f'snapshot could be retrieved.\n{checks.refused_message(url)}', end='', file=sys.stderr)
        handoff.open_for_user(url)
    return {}, None, None


def save_web(url, args, d, used_method, copies=None):
    """Web pages and YouTube videos → docs/ or transcripts/. copies: {url: bytes} of the page's
    images that are already here (a saved page's)."""
    youtube = ENABLE_YOUTUBE and yt.is_youtube(url)
    if notes.read_only(args):
        if args.download:
            print('--download only works when saving (--project/--category) — skipped.', file=sys.stderr)
        if youtube:
            yt.present_youtube(d, url)
        else:
            print(d.get('content', ''), end='')
        return

    # Don't save an empty note
    if d.get('wordCount', 0) <= MIN_WORDS and not youtube:
        print('No content retrieved — skipping save.', file=sys.stderr)
        return

    title = d.get('title', '') or notes.title_from_content(d.get('content', ''))
    if (program := compiled.program()) and (answer := compiled.call(
            program, 'note', page=d, url=url, method=used_method, created=args.created, filename=args.filename,
            youtube=youtube)):
        note, filename = answer['note'], answer['filename']   # defuddle-web: the note and its name
    else:
        slug = None if args.filename else jobs.in_background(vault.generate_filename, title)
        if youtube:
            note = yt.build_youtube(d, url, args.project, args.created)
        else:
            note = build_article(d, url, args.project, args.created, method=used_method)
        filename = slug.result() if slug else args.filename

    def finish(note, save_dir, filename):
        if not (args.download and youtube):
            return note
        local = yt.download_youtube(url, save_dir, filename, args.video_quality, args.audio_quality)
        if not local:
            print('WARNING: download failed after 2 attempts — nothing saved locally; '
                  'the note keeps the YouTube embed.', file=sys.stderr)
            return note
        # Swap the YouTube embed for the local file; the URL stays in the frontmatter
        return re.sub(r'^!\[\]\(https://youtu\.be/[^)]+\)$', f'![]({local})', note, count=1, flags=re.M)

    download = [url, args.video_quality, args.audio_quality] if youtube and args.download else None
    notes.save_note(note, args, 'transcripts' if youtube else 'docs', filename, source_url=url,
                    finish=finish if download else None, copies=copies, download=download)

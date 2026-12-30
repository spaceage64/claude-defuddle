"""Pages to Markdown: defuddle's parser, a site's own .md source, title fixes."""

import functools, html, json, os, re, shutil, subprocess
from typing import TypedDict
from urllib.parse import quote, unquote, urljoin, urlparse
from lib.config import BROWSER_UA, MIN_WORDS
from lib import mdtext, programs
from lib.web import archives, checks, http, links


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
        root = programs.run('npm', 'root', '-g', timeout=30).strip()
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
        fences.append('\n\n```\n' + mdtext.strip_tags(m.group(1)).strip() + '\n```\n')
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


class Page(TypedDict, total=False):
    """A page as the steps pass it on (a plain dict; this names its fields). defuddle's parser gives
    most of them; text got another way (a .md source, an archived API, stripped HTML) is made into
    one by page_dict."""
    content: str          # the page as Markdown
    wordCount: int
    title: str
    site: str             # the site's name, else its host without www.
    author: str
    published: str        # a date, as the page gives it
    updated: str          # a CMS's last change (archived content API)
    description: str
    metaTags: list        # the page's <meta> tags: scholarly pages are recognised by them
    schemaOrgData: object # its schema.org data, which may state the article's length
    declaredWords: int    # that stated length (0: none), kept from step to step
    archive_url: str      # the archived copy it was read from (a second 'url' in the note)
    pdf: bool             # the link gave a PDF instead (fetch_article)


def page_dict(content, url, title='', **more) -> Page:
    """A page as the parser gives one (content, wordCount, title, site, author, published), for text
    got another way: the site is url's, no author or date unless more has them."""
    return {'content': content, 'wordCount': len(content.split()), 'title': title,
            'site': links.site_name(url), 'author': '', 'published': '', **more}


def html_title(page):
    """The text of a page's <title>, or ''."""
    m = re.search(r'<title[^>]*>(.*?)</title>', page, re.IGNORECASE | re.DOTALL)
    return mdtext.strip_tags(m.group(1)).strip() if m else ''


def img_sources(page, base):
    """The addresses of a page's <img> elements, absolute (against base), without inline data: images."""
    found = (html.unescape(s) for s in re.findall(r'<img\b[^>]*?\bsrc=["\']?([^"\'\s>]+)', page, re.I))
    return [urljoin(base, s) for s in found if not s.startswith('data:')]


# An Obsidian image embed, ![[name.png]] (Obsidian Publish pages, a site's .md source)
_WIKILINK_IMAGE = re.compile(r'!\[\[([^\]]+\.(?:png|jpg|jpeg|gif|webp|svg|avif))\]\]', re.IGNORECASE)


def html_as_markdown(page, url):
    """A page's HTML converted to markdown by stripping its scripts and tags, for pages the parser
    finds nothing in (plain text served as HTML, odd markup). A defuddle-style dict."""
    raw = resolve_img_tags(page, url)
    # Prefer <title> (browser tab, more descriptive) over <h1> (often too generic)
    title = html_title(raw)
    if not title:
        h1_m = re.search(r'<h1[^>]*>(.*?)</h1>', raw, re.IGNORECASE | re.DOTALL)
        if h1_m:
            title = mdtext.strip_tags(h1_m.group(1)).strip()
    return page_dict(html_to_markdown(raw), url, title)


def resolve_wikilink_images(content, url):
    """Replace Obsidian ![[image.ext]] wikilinks with real URLs.
    Fetches the page with a browser UA to extract <img> src attributes and map them by filename."""
    if not _WIKILINK_IMAGE.search(content):
        return content
    try:
        result = http.curl(url, '-A', BROWSER_UA, max_time=25)
        html_str = result.stdout.decode('utf-8', errors='replace')
        img_map = {os.path.basename(urlparse(src).path).lower(): src for src in img_sources(html_str, url)}
        img_map.pop('', None)
        def _replace(m):
            filename = m.group(1)
            resolved = img_map.get(filename.lower())
            return f'![{filename}]({resolved})' if resolved else m.group(0)
        return _WIKILINK_IMAGE.sub(_replace, content)
    except Exception:
        return content


def _names_site(text, host, only=False):
    """Whether text names the site at host: its domain's name in it (Wikipedia for
    en.wikipedia.org) or its initials (Dictionary of Irish Biography for dib.ie). only: text is
    nothing but that name."""
    words = re.findall(r'[^\W_]+', text.lower())
    name = links.domain(host).split('.')[0]
    initials = ''.join(w[0] for w in words if w not in ('of', 'the', 'and', 'for', 'de', 'la'))
    joined = ''.join(words)
    return len(name) > 1 and (name in (joined, initials) if only else name in joined or name == initials)


def parse_page(page, url, original=None) -> Page:
    """A fetched page parsed like a live one, so only the real content is kept: page is its HTML
    (or plain text), url where it came from (its links and the parser's site rules go by it),
    original the live link when url is an archived copy. The script-strip conversion only when
    the parser finds nothing usable. In an archived copy, links into the archive point to the live
    page again; archived images keep their snapshot URL (the original may be gone). archive.is
    copies lose its header and scroll footer."""
    archived, original = bool(links._ARCHIVE_HOST.match(url)), original or url
    d = fetch_defuddle(url, page=page)
    if not checks.usable(d):
        stripped = html_as_markdown(page, url)
        d = stripped if stripped['wordCount'] > d.get('wordCount', 0) else d
    if not d:
        return {}
    d = dict(d)
    content = d.get('content') or ''
    if archived:
        content = re.sub(r'(!\[[^\]]*\]\()?' + links._ARCHIVE_PREFIX.pattern, lambda m: m.group(0) if m.group(1) else '', content)
        # the page's relative links, resolved against the archive's own address: back to the site
        site = '{0.scheme}://{0.netloc}/'.format(urlparse(original))
        content = re.sub(r'\]\(https?://(?:web\.archive\.org|arquivo\.pt)/(?!web/|wayback/|noFrame/)', '](' + site, content)
    d['content'] = resolve_wikilink_images(content, original)
    d['wordCount'] = len(d['content'].split())
    host = urlparse(original).netloc
    if d.get('site') and _names_site(d.get('title', ''), host, only=True) and not _names_site(d['site'], host):
        d['title'], d['site'] = d['site'], d['title']   # 'Boyle, Roger | Dictionary of Irish Biography', split the wrong way
    if not d.get('site') or 'archive' in d['site'].lower():
        d['site'] = links.site_name(original)
    if re.match(r'https?://' + links.ARCHIVE_TODAY + '/', url):
        d = archives.clean_archive_content(d, original)
    return d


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
        raw, final_url = got.text(), got.url

        # Only the page's own source: docs sites also link other pages' .md files (and paywall
        # redirect pages random GitHub/CDN ones). Error pages are rejected below.
        original_netloc = urlparse(url).netloc
        own_md = (final_url or url).split('#')[0].split('?')[0].rstrip('/') + '.md'
        publish_md = re.findall(r'preloadPage=\w+\("(https://[^"]+\.md)"\)', raw)

        # Fetch the raw .md file (an HTML error page is not markdown)
        for md_url in [own_md] + publish_md[:1]:
            md = got.get(md_url, 25)
            if md and md.status == 200 and 'html' not in md.headers.get('content-type', '') \
                    and not md.is_pdf():
                body = md.text()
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
        for s in img_sources(raw, final_url or url):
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
            content = _WIKILINK_IMAGE.sub(lambda m: f'![{m.group(1)}]({assets_base}{quote(m.group(1), safe="")})', content)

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

        return page_dict(content, url, title)
    except Exception:
        return None

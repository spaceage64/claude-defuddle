"""A page's images: downloaded, from saved pages, Safari's cache or archives."""

import base64, collections, os, re, shlex, sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote, urlparse
from lib.config import COLOR_FIGURES, ENABLE_IMAGE_COMPRESSION, GRAYSCALE_FIGURES, IMAGE_JOBS, INVERT_FIGURES
from lib import figures, files, imaging, state, yt
from lib.web import compiled, http, ladder, links, safari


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
                              if not (src.startswith(('data:', 'img/', 'vid/')) or yt.is_youtube(src))))
    if not srcs:
        return content
    # Create img/ only once there is a real image to save
    os.makedirs(img_dir, exist_ok=True)
    copies = copies or {}
    headers = IMAGE_HEADERS | ({'Referer': source_url} if source_url else {})
    failed = {}   # src → why it couldn't be got (what the site answered)
    tmp_name = lambda i: os.path.join(img_dir, f'.{filename_base}-{i}.download')
    # With defuddle-web: the downloads all at once, IMAGE_JOBS at a time; src → None (got) or why not
    downloaded = {}
    todo = [(src, tmp_name(i)) for i, src in enumerate(srcs) if src.startswith('http') and not _local_copy(src, copies)]
    if todo and (program := compiled.program()) and (answer := compiled.call(
            program, 'images', items=todo, headers=headers, jobs=IMAGE_JOBS)):
        downloaded = {src: answer['failed'].get(src) for src, _ in todo}

    def fetch(i, src):
        """Save one image under a temporary name; returns its final path, or None."""
        tmp_path = tmp_name(i)
        final = None
        if src.startswith('http'):
            def _write(data):
                with open(tmp_path, 'wb') as f:
                    f.write(data)
                return imaging._is_valid_image(tmp_path) or None

            try:
                local, why = _local_copy(src, copies), None
                if not local and src in downloaded:   # already done by defuddle-web
                    why = downloaded.pop(src)
                    ok = why is None
                else:
                    ok = (local and _write(local)) or \
                        (http.curl(src, '-o', tmp_path, max_time=30).returncode == 0 and os.path.exists(tmp_path)
                         and imaging._is_valid_image(tmp_path)) or \
                        ladder.ladder(src, lambda got: _write(got.body), ladder.IMAGE_ARCHIVE_STEPS, 30, headers=headers,
                                      quiet=True)
                if ok:
                    final = imaging.finalize_image(tmp_path)
                else:
                    failed[src] = why or next(iter(state.refused.get(src) or []),
                                              ': not found or not an image').split(': ', 1)[1]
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
                    final = imaging.finalize_image(tmp_path)
                except Exception:
                    final = None
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)   # failed download, or not an image
        if final and imaging._is_blank_image(final):
            os.unlink(final)
            return 'blank'
        return final

    with ThreadPoolExecutor(max(1, IMAGE_JOBS)) as ex:
        finals = list(ex.map(fetch, range(len(srcs)), srcs))
    # The page in a hidden Safari window (now, or already for the page itself): its images from Safari's cache
    if failed and source_url and (source_url in state.safari_loaded or safari.safari_load(source_url)):
        cached = safari.cache_wait(list(failed))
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
              'window.' if source_url in state.safari_loaded else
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
        changed, invert = figures.optimize_figures(saved, shrink and GRAYSCALE_FIGURES, shrink and COLOR_FIGURES,
                                           INVERT_FIGURES, bool(images_dict))
        for old, new in changed.items():
            content = content.replace(f'(img/{os.path.basename(old)})', f'(img/{os.path.basename(new)})')
        for path in invert:
            content = content.replace(f'(img/{os.path.basename(path)})', f'(img/{os.path.basename(path)}#invert)')
    # Don't leave an empty img/ behind when every download failed
    if os.path.isdir(img_dir) and not files.listdir(img_dir):
        os.rmdir(img_dir)
    return content


def retry_images(path):
    """--retry-images: get the images a saved note still links to on the web once more (after the
    user opened the page in Safari, from its cache), into its img/ after the ones it has."""
    path = os.path.abspath(os.path.expanduser(path))
    with open(path, encoding='utf-8') as f:
        note = f.read()
    m = re.search(r'^url:\n((?:  - [^\n]+\n)+)', note[:4000], re.M)
    urls = [u.strip('"') for u in re.findall(r'  - (.+)', m.group(1))] if m else []
    url = next((u for u in urls if not links._ARCHIVE_HOST.match(u)), urls[0] if urls else None)
    folder, base = os.path.split(path)
    base = os.path.splitext(base)[0]
    numbers = [int(n) for n in re.findall(rf'^{re.escape(base)}-(\d+)\.', '\n'.join(
        files.listdir(os.path.join(folder, 'img')) if os.path.isdir(os.path.join(folder, 'img')) else []), re.M)]
    online = lambda text: len(set(re.findall(r'!\[[^\]]*\]\((https?://[^)\s]+)', text)))
    before = online(note)
    note = download_images(note, folder, base, source_url=url, number_from=max(numbers, default=0) + 1)
    if online(note) < before:
        files.write_text(path, note)
    print(f'Saved {before - online(note)} of {before} images that were still online, in {os.path.join(folder, "img")}')

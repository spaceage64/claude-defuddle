"""Image files: their type, conversion and compression."""

import os, shutil, subprocess, sys, tempfile
from lib.config import ENABLE_IMAGE_COMPRESSION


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
